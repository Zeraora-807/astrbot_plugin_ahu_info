from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import unescape
from typing import Any
from urllib.parse import urljoin

import requests
import urllib3

from .ahu_des import str_enc

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover - fallback keeps importable without bs4
    BeautifulSoup = None


class AhuError(Exception):
    pass


@dataclass
class Exam:
    course_name: str
    exam_type: str
    exam_time: str
    campus: str
    building: str
    room: str
    seat_number: str | None
    is_finished: bool

    @property
    def location(self) -> str:
        parts = [self.campus.replace("校区", "") if self.campus else "", self.room or self.building]
        return " ".join(part for part in parts if part).strip() or "地点待定"


@dataclass
class ScheduleItem:
    course_name: str
    teacher_names: str
    room: str
    weekday: int
    start_unit: int
    end_unit: int
    weeks: list[int]
    weeks_text: str
    start_time: str | None
    end_time: str | None


class AhuClient:
    CAS_BASE = "https://one.ahu.edu.cn/cas"
    JW_BASE = "https://jw.ahu.edu.cn"
    JW_SSO = f"{JW_BASE}/student/sso/login"
    DEFAULT_SEMESTER_ID = 112
    UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0"
    )

    def __init__(self, username: str, password: str, timeout: int = 30, verify_ssl: bool = False):
        self.username = username
        self.password = password
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        if not verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.UA})
        self._student_ids: dict[str, int] = {}
        self._logged_in = False

    def login(self) -> None:
        lt, execution = self._fetch_login_page(self.JW_SSO)
        encrypted = str_enc(self.username + self.password + lt, "1", "2", "3")
        ul, pl = len(self.username), len(self.password)
        self._device_auth(encrypted, ul, pl, self.JW_SSO)
        castgc = self._submit_login(encrypted, ul, pl, lt, execution, self.JW_SSO)
        ticket_url = self._exchange_ticket_url(castgc, self.JW_SSO)
        response = self.session.get(ticket_url, timeout=self.timeout, verify=self.verify_ssl, allow_redirects=True)
        if response.status_code >= 400:
            raise AhuError(f"教务 SSO 登录失败：HTTP {response.status_code}")
        if not self.session.cookies.get("SESSION", domain="jw.ahu.edu.cn"):
            # Some deployments do not expose cookie domains to requests' simple lookup.
            if not any(cookie.name == "SESSION" and "jw.ahu.edu.cn" in cookie.domain for cookie in self.session.cookies):
                raise AhuError("未获取到教务 SESSION，可能是 CAS 登录失败或教务系统变更。")
        self._logged_in = True

    def check_login(self) -> None:
        self.login()

    def get_semesters(self) -> list[dict[str, Any]]:
        self._ensure_login()
        response = self._jw_get("/student/for-std/course-table", accept="text/html,*/*")
        html = response.text
        if BeautifulSoup:
            soup = BeautifulSoup(html, "html.parser")
            select = soup.find("select", id="allSemesters")
            if select:
                result = []
                for option in select.find_all("option"):
                    value = option.get("value")
                    if value and value.isdigit():
                        result.append({"id": int(value), "name": option.get_text(strip=True)})
                return sorted(result, key=lambda item: item["id"], reverse=True)

        block_match = re.search(r'<select[^>]*id="allSemesters"[^>]*>(.*?)</select>', html, re.S)
        if not block_match:
            return []
        semesters = [
            {"id": int(m.group(1)), "name": unescape(m.group(2)).strip()}
            for m in re.finditer(r'<option\s+value="(\d+)"\s*>([^<]+)</option>', block_match.group(1))
        ]
        return sorted(semesters, key=lambda item: item["id"], reverse=True)

    def get_exams(self, include_finished: bool = False) -> list[Exam]:
        self._ensure_login()
        student_id = self._resolve_student_id("exam")
        response = self._jw_get(f"/student/for-std/exam-arrange/info/{student_id}", accept="text/html,*/*")
        exams = self._parse_exam_html(response.text)
        if not include_finished:
            exams = [exam for exam in exams if not exam.is_finished]
        return exams

    def get_grades(self) -> dict[str, Any]:
        self._ensure_login()
        student_id = self._resolve_student_id("grade")
        response = self._jw_get(f"/student/for-std/grade/sheet/info/{student_id}", accept="application/json,*/*")
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise AhuError("成绩接口没有返回 JSON，可能登录已失效。请联系管理员") from exc

    def get_gpa(self) -> dict[str, Any] | None:
        self._ensure_login()
        student_id = self._resolve_student_id("grade")
        response = self._jw_get(f"/student/for-std/grade/sheet/semester-index/{student_id}", accept="text/html,*/*")
        return self._parse_gpa(response.text)

    def get_schedule(self, semester_id: int | None = None) -> dict[str, Any]:
        self._ensure_login()
        semester_id = semester_id or self.DEFAULT_SEMESTER_ID
        path = f"/student/for-std/course-table/semester/{semester_id}/print-data"
        response = self._jw_get(path, params={"semesterId": semester_id, "hasExperiment": "false"}, accept="application/json,*/*")
        try:
            print_data = response.json()
        except json.JSONDecodeError as exc:
            raise AhuError("课表接口没有返回 JSON，可能登录已失效。请联系管理员。") from exc

        get_data = None
        try:
            get_data_resp = self._jw_get(
                "/student/for-std/course-table/get-data",
                params={"semesterId": semester_id, "dataId": 22720, "bizTypeId": 2},
                accept="application/json,*/*",
            )
            get_data = get_data_resp.json()
        except Exception:
            get_data = None

        student_tables = print_data.get("studentTableVms") or []
        student = student_tables[0] if student_tables else {}
        activities = student.get("activities") or []
        return {
            "student": student,
            "current_week": (get_data or {}).get("currentWeek"),
            "week_indices": (get_data or {}).get("weekIndices") or list(range(1, 21)),
            "items": [self._activity_to_item(item) for item in activities],
        }

    @property
    def logged_in(self) -> bool:
        return self._logged_in

    def _ensure_login(self) -> None:
        if not self._logged_in:
            if not self.password:
                raise AhuError("教务登录已失效，请私聊重新绑定账号。")
            self.login()

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        kwargs.setdefault("verify", self.verify_ssl)
        try:
            return self.session.request(method, url, **kwargs)
        except requests.Timeout as exc:
            raise AhuError(f"AHU 系统响应超时（{self.timeout} 秒），请稍后重试或联系管理员。") from exc
        except requests.RequestException as exc:
            raise AhuError(f"AHU 网络请求失败：{exc}") from exc

    def _jw_get(self, path: str, params: dict[str, Any] | None = None, accept: str = "*/*") -> requests.Response:
        url = urljoin(self.JW_BASE, path)
        try:
            response = self._request(
                "GET",
                url,
                params=params,
                allow_redirects=False,
                headers={"Accept": accept, "x-requested-with": "XMLHttpRequest", "User-Agent": self.UA},
            )
        except AhuError as exc:
            if "响应超时" not in str(exc):
                raise
            time.sleep(1)
            response = self._request(
                "GET",
                url,
                params=params,
                allow_redirects=False,
                headers={"Accept": accept, "x-requested-with": "XMLHttpRequest", "User-Agent": self.UA},
            )
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("Location", "")
            if "cas/login" in location or "/cas/" in location:
                self._logged_in = False
                raise AhuError("教务登录已失效，请私聊重新绑定账号。")
        if not response.ok:
            raise AhuError(f"教务请求失败：HTTP {response.status_code}")
        response.encoding = response.encoding or "utf-8"
        return response

    def _fetch_login_page(self, service: str) -> tuple[str, str]:
        response = self._request("GET", f"{self.CAS_BASE}/login", params={"service": service}, allow_redirects=False)
        html = response.text
        lt = re.search(r'name="lt"\s+value="([^"]+)"', html)
        execution = re.search(r'name="execution"\s+value="([^"]+)"', html)
        if not lt or not execution:
            raise AhuError("CAS 登录页缺少 lt/execution 字段。")
        return lt.group(1), execution.group(1)

    def _device_auth(self, encrypted: str, ul: int, pl: int, service: str) -> None:
        response = self._request(
            "POST",
            f"{self.CAS_BASE}/device",
            data={"ul": str(ul), "pl": str(pl), "rsa": encrypted, "method": "login"},
            headers={
                "User-Agent": self.UA,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Referer": f"{self.CAS_BASE}/login?service={service}",
            },
        )
        try:
            info = response.json().get("info")
        except Exception as exc:
            raise AhuError("CAS device 预校验返回异常。") from exc
        if info == "ok":
            return
        if info == "nf":
            raise AhuError("学号或密码错误。")
        raise AhuError(f"CAS device 预校验失败：{info or 'unknown'}")

    def _submit_login(self, encrypted: str, ul: int, pl: int, lt: str, execution: str, service: str) -> str:
        response = self._request(
            "POST",
            f"{self.CAS_BASE}/login",
            params={"service": service},
            data={"rsa": encrypted, "ul": str(ul), "pl": str(pl), "lt": lt, "execution": execution, "_eventId": "submit"},
            allow_redirects=False,
            headers={
                "User-Agent": self.UA,
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": f"{self.CAS_BASE}/login?service={service}",
            },
        )
        castgc = self.session.cookies.get("CASTGC", domain="one.ahu.edu.cn") or response.cookies.get("CASTGC")
        if not castgc:
            for cookie in self.session.cookies:
                if cookie.name == "CASTGC":
                    castgc = cookie.value
                    break
        if not castgc:
            raise AhuError(f"CAS 表单提交失败：未获取 CASTGC，HTTP {response.status_code}")
        return castgc

    def _exchange_ticket_url(self, castgc: str, service: str) -> str:
        response = self._request(
            "GET",
            f"{self.CAS_BASE}/login",
            params={"service": service},
            headers={"User-Agent": self.UA, "Cookie": f"CASTGC={castgc}"},
            allow_redirects=False,
        )
        location = response.headers.get("Location")
        if not location or "ticket=" not in location:
            raise AhuError("CAS 未返回教务系统 ticket。")
        return location

    def _resolve_student_id(self, kind: str) -> int:
        if kind in self._student_ids:
            return self._student_ids[kind]
        path = "/student/for-std/exam-arrange" if kind == "exam" else "/student/for-std/grade/sheet"
        response = self._request(
            "GET",
            f"{self.JW_BASE}{path}",
            params={"semesterId": self.DEFAULT_SEMESTER_ID},
            allow_redirects=False,
            headers={"User-Agent": self.UA, "x-requested-with": "XMLHttpRequest"},
        )
        location = response.headers.get("Location", "")
        match = re.search(r"/(\d+)(?:\?.*)?$", location.rstrip("/"))
        if not match:
            raise AhuError(f"无法从教务跳转地址解析 studentId：{location or 'empty'}")
        student_id = int(match.group(1))
        self._student_ids[kind] = student_id
        return student_id

    def _parse_exam_html(self, html: str) -> list[Exam]:
        seat_map = self._extract_seat_map(html)
        if not BeautifulSoup:
            raise AhuError("缺少必要依赖，无法解析考试页面。")
        soup = BeautifulSoup(html, "html.parser")
        table = soup.find(id="exams")
        if not table:
            return []
        exams: list[Exam] = []
        for row in table.select("tbody > tr"):
            classes = row.get("class") or []
            if "finished" not in classes and "unfinished" not in classes:
                continue
            cells = row.find_all("td", recursive=False)
            if len(cells) < 2:
                continue
            first, second = cells[0], cells[1]
            time_el = first.select_one(".time")
            exam_time = time_el.get_text(" ", strip=True) if time_el else ""
            spans = [span.get_text(" ", strip=True) for span in first.select("> div > span")]
            spans = [text for text in spans if text and not text.startswith("座位")]
            campus = spans[0] if len(spans) > 0 else ""
            building = spans[1] if len(spans) > 1 else ""
            room = spans[2] if len(spans) > 2 else ""
            seat_el = first.select_one("[id^=seat-]")
            seat_id = int(seat_el["id"].replace("seat-", "")) if seat_el and seat_el.get("id", "").replace("seat-", "").isdigit() else None
            course_el = second.select_one("div > span")
            type_el = second.select_one(".tag-span")
            status = cells[2].get_text(" ", strip=True) if len(cells) > 2 else ""
            exams.append(
                Exam(
                    course_name=course_el.get_text(" ", strip=True) if course_el else "",
                    exam_type=type_el.get_text(" ", strip=True) if type_el else "考试",
                    exam_time=exam_time,
                    campus=campus,
                    building=building,
                    room=room,
                    seat_number=str(seat_map[seat_id]) if seat_id in seat_map else None,
                    is_finished=("finished" in classes) or ("已" in status),
                )
            )
        return [exam for exam in exams if exam.course_name or exam.exam_time]

    def _extract_seat_map(self, html: str) -> dict[int, int]:
        match = re.search(r"var\s+studentExamList\s*=\s*\[(.+?)\];", html, re.S)
        if not match:
            return {}
        result: dict[int, int] = {}
        for obj in _split_top_level_objects(match.group(1)):
            id_match = re.search(r"['\"]id['\"]\s*:\s*(\d+)", obj)
            seat_match = re.search(r"['\"]seatNo['\"]\s*:\s*(\d+)", obj)
            if id_match and seat_match:
                result[int(id_match.group(1))] = int(seat_match.group(1))
        return result

    def _parse_gpa(self, html: str) -> dict[str, Any] | None:
        match = re.search(r"var\s+gpaSemesterModel\s*=\s*(\{.+?\});", html, re.S)
        if not match:
            return None
        text = match.group(1)
        prefix = text.split("'gpaSemesterSubs'", 1)[0]
        after_subs = _after_subs_array(text)
        return {
            "gpa": _extract_num(prefix, "gpa"),
            "totalCredits": _extract_num(after_subs, "totalCredits"),
            "inPlanCredits": _extract_num(after_subs, "inPlanCredits"),
            "outPlanCredits": _extract_num(after_subs, "outPlanCredits"),
            "majorRank": _extract_int(after_subs, "majorRank"),
            "majorHeadCount": _extract_int(after_subs, "majorHeadCount"),
        }

    def _activity_to_item(self, item: dict[str, Any]) -> ScheduleItem:
        teachers = item.get("teacherNames") or item.get("teachers") or []
        if isinstance(teachers, list):
            teacher_names = "、".join(str(name) for name in teachers if name)
        else:
            teacher_names = str(teachers or "")
        return ScheduleItem(
            course_name=str(item.get("courseName") or "未知课程"),
            teacher_names=teacher_names,
            room=str(item.get("room") or ""),
            weekday=int(item.get("weekday") or 0),
            start_unit=int(item.get("startUnit") or 0),
            end_unit=int(item.get("endUnit") or 0),
            weeks=[int(week) for week in (item.get("weekIndexes") or []) if str(week).isdigit()],
            weeks_text=str(item.get("weeksStr") or ""),
            start_time=_fmt_time(item.get("startTime")),
            end_time=_fmt_time(item.get("endTime")),
        )


def flatten_grades(payload: dict[str, Any]) -> list[dict[str, Any]]:
    id_to_semester = payload.get("id2semesters") or {}
    grouped = payload.get("semesterId2studentGrades") or {}
    rows: list[dict[str, Any]] = []
    for semester_id, grades in grouped.items():
        semester = id_to_semester.get(str(semester_id), {})
        semester_name = semester.get("nameZh") or semester.get("name") or str(semester_id)
        for grade in grades or []:
            row = dict(grade)
            row.setdefault("semesterId", int(semester_id) if str(semester_id).isdigit() else semester_id)
            row["semesterName"] = row.get("semesterName") or semester_name
            rows.append(row)
    return rows


def latest_grades(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    grouped = payload.get("semesterId2studentGrades") or {}
    id_to_semester = payload.get("id2semesters") or {}
    for semester_id in sorted(grouped.keys(), key=lambda value: int(value) if str(value).isdigit() else 0, reverse=True):
        grades = grouped.get(semester_id) or []
        if grades:
            semester = id_to_semester.get(str(semester_id), {})
            return semester.get("nameZh") or str(semester_id), grades
    return "暂无学期", []


def filter_schedule(items: list[ScheduleItem], week: int | None, weekday: int | None) -> list[ScheduleItem]:
    result = []
    for item in items:
        if week is not None and item.weeks and week not in item.weeks:
            continue
        if weekday is not None and item.weekday != weekday:
            continue
        result.append(item)
    return sorted(result, key=lambda item: (item.weekday, item.start_unit, item.end_unit, item.course_name))


def target_weekday(keyword: str) -> int | None:
    today = datetime.now()
    if keyword == "今天":
        return today.isoweekday()
    if keyword == "明天":
        return (today + timedelta(days=1)).isoweekday()
    return None


def _split_top_level_objects(text: str) -> list[str]:
    result: list[str] = []
    depth = 0
    start = -1
    for index, char in enumerate(text):
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                result.append(text[start : index + 1])
                start = -1
    return result


def _extract_num(text: str, key: str) -> float | None:
    match = re.search(rf"'{re.escape(key)}':\s*([\d.]+)", text)
    return float(match.group(1)) if match else None


def _extract_int(text: str, key: str) -> int | None:
    match = re.search(rf"'{re.escape(key)}':\s*(\d+)", text)
    return int(match.group(1)) if match else None


def _after_subs_array(text: str) -> str:
    marker = "'gpaSemesterSubs':"
    start = text.find(marker)
    if start < 0:
        return text
    pos = start + len(marker)
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text) or text[pos] != "[":
        return text
    depth = 0
    for index in range(pos, len(text)):
        if text[index] == "[":
            depth += 1
        elif text[index] == "]":
            depth -= 1
            if depth == 0:
                return text[index + 1 :]
    return text


def _fmt_time(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    if len(text) == 4 and text.isdigit():
        return f"{text[:2]}:{text[2:]}"
    return text

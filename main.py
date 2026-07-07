from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from . import DATA_DIR, is_reply_enabled
from .ahu_client import (
    AhuClient,
    AhuError,
    filter_schedule,
    flatten_grades,
    latest_grades,
    target_weekday,
)
from .libraries.playwright_renderer import renderer
from .libraries.template_renderer import render_template

USER_DATA_FILE = DATA_DIR / "user_bindings.json"


def init_data() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    if not USER_DATA_FILE.exists():
        USER_DATA_FILE.write_text("{}", encoding="utf-8")


def load_user_bindings() -> dict[str, dict[str, str]]:
    init_data()
    try:
        return json.loads(USER_DATA_FILE.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("AHU user binding file is broken, resetting.")
        return {}


def save_user_bindings(data: dict[str, dict[str, str]]) -> None:
    init_data()
    USER_DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


async def delayed_cleanup(path: str, delay: float = 8.0) -> None:
    await asyncio.sleep(delay)
    try:
        os.unlink(path)
    except OSError:
        pass


@register("astrbot_plugin_ahu_info", "Genarch", "安徽大学教务信息查询", "3.0.0")
class AhuInfoPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        init_data()
        self.config = config or {}
        self.timeout = int(self.config.get("request_timeout", 30))
        self.verify_ssl = bool(self.config.get("verify_ssl", False))
        self.enable_reply = bool(self.config.get("enable_reply", True))
        self.default_semester_id = int(self.config.get("default_semester_id", AhuClient.DEFAULT_SEMESTER_ID))
        self.max_grade_items = int(self.config.get("max_grade_items", 12))
        self._client_cache: dict[str, AhuClient] = {}
        self._sync_module_config()
        logger.info("astrbot_plugin_ahu_info loaded")

    def _sync_module_config(self) -> None:
        import sys

        pkg_name = __name__.rsplit(".", 1)[0]
        module = sys.modules.get(pkg_name)
        if module:
            setattr(module, "_ENABLE_REPLY", self.enable_reply)

    @filter.regex(r"^(?:安大帮助|ahu帮助|/ahu)$")
    async def help(self, event: AstrMessageEvent):
        text = "安大教务查询命令：\n绑定安大 学号 密码\n安大解绑\n安大考试 / 安大考试 全部\n安大成绩 / 安大成绩 全部\n安大绩点\n安大课表 今天 / 明天 / 本周 / 第N周\n安大学期"
        yield await self._card_result(event, {
            "title": "安大教务查询",
            "subtitle": "所有敏感查询建议私聊使用。绑定命令已自动限制为私聊。",
            "metrics": [
                {"label": "当前版本", "value": "v3.0"},
                {"label": "输出模式", "value": "HTML 卡片"},
                {"label": "默认超时", "value": f"{self.timeout}s"},
            ],
            "sections": [{
                "title": "可用命令",
                "items": [
                    {"title": "绑定安大 学号 密码", "badge": "私聊", "badge_class": "warn", "meta": ["绑定账号并建立教务会话"]},
                    {"title": "安大考试 / 安大考试 全部", "badge": "考试", "meta": ["查询考试时间、地点和座位"]},
                    {"title": "安大成绩 / 安大成绩 全部", "badge": "成绩", "meta": ["查询最新学期或全部已发布成绩"]},
                    {"title": "安大绩点", "badge": "GPA", "meta": ["查询 GPA、学分与专业排名"]},
                    {"title": "安大课表 今天 / 明天 / 本周 / 第N周", "badge": "课表", "meta": ["查询指定范围的课程安排"]},
                    {"title": "安大学期 / 安大解绑", "badge": "工具", "meta": ["查看学期 ID 或清除绑定"]},
                ],
            }],
        }, text)

    @filter.regex(r"^(?:绑定安大|绑定安大学号|安大绑定)\s+(\S+)\s+(\S+)$")
    async def bind_account(self, event: AstrMessageEvent):
        match = re.match(r"^(?:绑定安大|绑定安大学号|安大绑定)\s+(\S+)\s+(\S+)$", event.message_str.strip())
        if not match:
            return
        if event.message_obj and event.message_obj.group_id:
            text = "绑定包含账号密码，请私聊机器人发送：绑定安大 学号 密码"
            yield await self._status_card(event, "请私聊绑定", text, "warn")
            return
        username, password = match.group(1), match.group(2)
        try:
            client = await asyncio.to_thread(self._login_client, username, password)
        except Exception as exc:
            logger.warning(f"AHU bind failed for {username}: {exc}")
            text = f"绑定失败：{_friendly_error(exc)}"
            yield await self._status_card(event, "绑定失败", text, "bad")
            return

        sender_id = str(event.get_sender_id())
        bindings = load_user_bindings()
        bindings[sender_id] = {"username": username, "password": password}
        save_user_bindings(bindings)
        self._client_cache[sender_id] = client
        text = "绑定成功。之后可发送“安大考试”“安大成绩”“安大课表 今天”查询。"
        yield await self._status_card(event, "绑定成功", text, "good")

    @filter.regex(r"^(?:安大解绑|解绑安大)$")
    async def unbind_account(self, event: AstrMessageEvent):
        sender_id = str(event.get_sender_id())
        bindings = load_user_bindings()
        if sender_id in bindings:
            bindings.pop(sender_id, None)
            save_user_bindings(bindings)
            self._client_cache.pop(sender_id, None)
            yield await self._status_card(event, "已解绑", "已解绑安大账号。", "good")
        else:
            yield await self._status_card(event, "无需解绑", "你还没有绑定安大账号。", "warn")

    @filter.regex(r"^安大考试(?:\s+(全部))?$")
    async def query_exams(self, event: AstrMessageEvent):
        include_finished = "全部" in event.message_str
        binding = self._binding_or_none(event)
        if not binding:
            yield await self._status_card(event, "尚未绑定", _bind_hint(), "warn")
            return
        try:
            exams = await asyncio.to_thread(self._client(event, binding).get_exams, include_finished)
        except Exception as exc:
            logger.warning(f"AHU exam query failed: {exc}")
            yield await self._status_card(event, "考试查询失败", f"考试查询失败：{_friendly_error(exc)}", "bad")
            return
        if not exams:
            yield await self._status_card(event, "暂无考试安排", "暂无考试安排。", "good")
            return
        lines = ["近期考试安排："]
        items = []
        for exam in exams[:12]:
            status = "已结束" if exam.is_finished else "未结束"
            seat = exam.seat_number or "未公布"
            lines.append(f"{status}｜{exam.course_name}｜{exam.exam_type}")
            lines.append(f"时间：{exam.exam_time or '待定'}")
            lines.append(f"地点：{exam.location}｜座位：{seat}")
            items.append({
                "title": exam.course_name or "未知课程",
                "badge": status,
                "badge_class": "bad" if exam.is_finished else "good",
                "meta": [
                    f"类型：{exam.exam_type or '考试'}",
                    f"时间：{exam.exam_time or '待定'}",
                    f"地点：{exam.location}",
                    f"座位：{seat}",
                ],
            })
        if len(exams) > 12:
            lines.append(f"还有 {len(exams) - 12} 条未显示。")
        yield await self._card_result(event, {
            "title": "近期考试安排",
            "subtitle": "数据来自安徽大学教务系统考试安排页面。",
            "metrics": [
                {"label": "展示条数", "value": str(min(len(exams), 12))},
                {"label": "未结束", "value": str(sum(1 for exam in exams if not exam.is_finished))},
                {"label": "已结束", "value": str(sum(1 for exam in exams if exam.is_finished))},
            ],
            "sections": [{"title": "考试列表", "items": items}],
        }, "\n".join(lines))

    @filter.regex(r"^安大成绩(?:\s+(全部))?$")
    async def query_grades(self, event: AstrMessageEvent):
        show_all = "全部" in event.message_str
        binding = self._binding_or_none(event)
        if not binding:
            yield await self._status_card(event, "尚未绑定", _bind_hint(), "warn")
            return
        try:
            payload = await asyncio.to_thread(self._client(event, binding).get_grades)
        except Exception as exc:
            logger.warning(f"AHU grade query failed: {exc}")
            yield await self._status_card(event, "成绩查询失败", f"成绩查询失败：{_friendly_error(exc)}", "bad")
            return

        if show_all:
            rows = flatten_grades(payload)
            title = "全部成绩"
        else:
            title, rows = latest_grades(payload)
        if not rows:
            yield await self._status_card(event, "暂无成绩", "暂无已发布成绩。", "warn")
            return
        limit = max(1, self.max_grade_items)
        lines = [f"{title}："]
        items = []
        for row in rows[:limit]:
            course = row.get("courseName") or row.get("lessonName") or "未知课程"
            score = row.get("gaGrade") or "--"
            gp = row.get("gp")
            credits = row.get("credits")
            gp_text = f"｜绩点 {gp}" if gp is not None else ""
            credit_text = f"｜{credits} 学分" if credits is not None else ""
            lines.append(f"{course}：{score}{gp_text}{credit_text}")
            badge_class = _grade_badge_class(score)
            meta = [f"成绩：{score}"]
            if gp is not None:
                meta.append(f"绩点：{gp}")
            if credits is not None:
                meta.append(f"学分：{credits}")
            if row.get("courseProperty"):
                meta.append(f"课程属性：{row.get('courseProperty')}")
            items.append({
                "title": course,
                "badge": str(score),
                "badge_class": badge_class,
                "meta": meta,
            })
        if len(rows) > limit:
            lines.append(f"由于篇幅限制，还有 {len(rows) - limit} 条未显示，可发送“安大成绩 全部”。")
        passed = sum(1 for row in rows if str(row.get("gaGrade") or "").replace(".", "", 1).isdigit() and float(row.get("gaGrade")) >= 60)
        yield await self._card_result(event, {
            "title": title,
            "subtitle": "成绩数据来自教务系统，未发布课程不会展示为有效成绩。",
            "metrics": [
                {"label": "本次展示", "value": str(min(len(rows), limit))},
                {"label": "总条数", "value": str(len(rows))},
                {"label": "已及格", "value": str(passed)},
            ],
            "sections": [{"title": "成绩列表", "items": items}],
        }, "\n".join(lines))

    @filter.regex(r"^安大绩点$")
    async def query_gpa(self, event: AstrMessageEvent):
        binding = self._binding_or_none(event)
        if not binding:
            yield await self._status_card(event, "尚未绑定", _bind_hint(), "warn")
            return
        try:
            gpa = await asyncio.to_thread(self._client(event, binding).get_gpa)
        except Exception as exc:
            logger.warning(f"AHU GPA query failed: {exc}")
            yield await self._status_card(event, "绩点查询失败", f"绩点查询失败：{_friendly_error(exc)}", "bad")
            return
        if not gpa:
            yield await self._status_card(event, "未读取到 GPA", "未读取到 GPA 信息。", "warn")
            return
        rank = ""
        if gpa.get("majorRank") and gpa.get("majorHeadCount"):
            rank = f"\n专业排名：{gpa['majorRank']} / {gpa['majorHeadCount']}"
        text = (
            "绩点概览：\n"
            f"GPA：{_dash(gpa.get('gpa'))}\n"
            f"总学分：{_dash(gpa.get('totalCredits'))}\n"
            f"计划内学分：{_dash(gpa.get('inPlanCredits'))}"
            f"{rank}"
        )
        metrics = [
            {"label": "GPA", "value": _dash(gpa.get("gpa"))},
            {"label": "总学分", "value": _dash(gpa.get("totalCredits"))},
            {"label": "计划内学分", "value": _dash(gpa.get("inPlanCredits"))},
        ]
        if gpa.get("majorRank") and gpa.get("majorHeadCount"):
            metrics.append({"label": "专业排名", "value": f"{gpa['majorRank']} / {gpa['majorHeadCount']}"})
        yield await self._card_result(event, {
            "title": "绩点概览",
            "subtitle": "GPA 元数据来自成绩页面的教务统计模型。",
            "metric_columns": 2 if len(metrics) > 3 else 3,
            "metrics": metrics,
            "sections": [{
                "title": "说明",
                "items": [{"title": "该结果以教务系统页面当前展示为准", "badge": "GPA", "meta": ["若教务未生成统计模型，可能暂时无法读取。"]}],
            }],
        }, text)

    @filter.regex(r"^安大课表(?:\s+(\S+))?$")
    async def query_schedule(self, event: AstrMessageEvent):
        arg_match = re.match(r"^安大课表(?:\s+(\S+))?$", event.message_str.strip())
        arg = arg_match.group(1) if arg_match else None
        binding = self._binding_or_none(event)
        if not binding:
            yield await self._status_card(event, "尚未绑定", _bind_hint(), "warn")
            return
        try:
            data = await asyncio.to_thread(self._client(event, binding).get_schedule, self.default_semester_id)
        except Exception as exc:
            logger.warning(f"AHU schedule query failed: {exc}")
            yield await self._status_card(event, "课表查询失败", f"课表查询失败：{_friendly_error(exc)}", "bad")
            return

        week, weekday, title = self._schedule_target(arg, data.get("current_week"))
        items = filter_schedule(data["items"], week, weekday)
        if not items:
            yield await self._status_card(event, f"{title}暂无课程", f"{title}暂无课程。", "good")
            return
        lines = [f"{title}课表："]
        card_items = []
        for item in items[:18]:
            time_text = f"{item.start_time or ''}-{item.end_time or ''}".strip("-") or f"第 {item.start_unit}-{item.end_unit} 节"
            teacher = f"｜{item.teacher_names}" if item.teacher_names else ""
            room = f"｜{item.room}" if item.room else ""
            lines.append(f"周{_weekday_text(item.weekday)} {time_text}｜{item.course_name}{teacher}{room}")
            meta = [f"周{_weekday_text(item.weekday)}｜第 {item.start_unit}-{item.end_unit} 节"]
            if item.teacher_names:
                meta.append(f"教师：{item.teacher_names}")
            if item.room:
                meta.append(f"教室：{item.room}")
            if item.weeks_text:
                meta.append(f"周次：{item.weeks_text}")
            card_items.append({
                "title": item.course_name,
                "time": time_text,
                "badge": f"周{_weekday_text(item.weekday)}",
                "badge_class": "good",
                "meta": meta,
            })
        if len(items) > 18:
            lines.append(f"还有 {len(items) - 18} 条未显示。")
        yield await self._card_result(event, {
            "title": f"{title}课表",
            "subtitle": "课表来自教务系统 print-data 接口，按星期与节次排序。",
            "metrics": [
                {"label": "课程数", "value": str(len(items))},
                {"label": "目标周", "value": str(week or "当前")},
                {"label": "范围", "value": title},
            ],
            "sections": [{"title": "课程安排", "items": card_items}],
        }, "\n".join(lines))

    @filter.regex(r"^安大学期$")
    async def query_semesters(self, event: AstrMessageEvent):
        binding = self._binding_or_none(event)
        if not binding:
            yield await self._status_card(event, "尚未绑定", _bind_hint(), "warn")
            return
        try:
            semesters = await asyncio.to_thread(self._client(event, binding).get_semesters)
        except Exception as exc:
            logger.warning(f"AHU semester query failed: {exc}")
            yield await self._status_card(event, "学期查询失败", f"学期查询失败：{_friendly_error(exc)}", "bad")
            return
        if not semesters:
            yield await self._status_card(event, "未读取到学期", "未读取到学期列表。", "warn")
            return
        lines = ["可用学期："]
        lines.extend(f"{item['id']}｜{item['name']}" for item in semesters[:12])
        card_items = [
            {"title": item["name"], "badge": str(item["id"]), "meta": ["可在插件配置 default_semester_id 中使用该 ID。"]}
            for item in semesters[:12]
        ]
        yield await self._card_result(event, {
            "title": "可用学期",
            "subtitle": "从教务课表页面解析得到，ID 越大通常越新。",
            "metrics": [
                {"label": "展示数量", "value": str(min(len(semesters), 12))},
                {"label": "最新 ID", "value": str(semesters[0]["id"]) if semesters else "--"},
                {"label": "当前默认", "value": str(self.default_semester_id)},
            ],
            "sections": [{"title": "学期列表", "items": card_items}],
        }, "\n".join(lines))

    def _client(self, event: AstrMessageEvent, binding: dict[str, str]) -> AhuClient:
        sender_id = str(event.get_sender_id())
        cached = self._client_cache.get(sender_id)
        if cached and cached.username == binding["username"] and cached.password == binding["password"]:
            cached.timeout = self.timeout
            cached.verify_ssl = self.verify_ssl
            cached.DEFAULT_SEMESTER_ID = self.default_semester_id
            return cached
        client = self._new_client(binding["username"], binding["password"])
        self._client_cache[sender_id] = client
        return client

    def _new_client(self, username: str, password: str) -> AhuClient:
        client = AhuClient(username, password, timeout=self.timeout, verify_ssl=self.verify_ssl)
        client.DEFAULT_SEMESTER_ID = self.default_semester_id
        return client

    def _login_client(self, username: str, password: str) -> AhuClient:
        client = self._new_client(username, password)
        client.check_login()
        return client

    def _binding_or_none(self, event: AstrMessageEvent) -> dict[str, str] | None:
        return load_user_bindings().get(str(event.get_sender_id()))

    def _text_result(self, event: AstrMessageEvent, text: str):
        if is_reply_enabled() and event.message_obj and getattr(event.message_obj, "message_id", None):
            return event.chain_result([Comp.Reply(id=event.message_obj.message_id), Comp.Plain(text)])
        return event.plain_result(text)

    async def _card_result(self, event: AstrMessageEvent, data: dict[str, Any], fallback_text: str):
        try:
            data = {
                "stamp": datetime.now().strftime("%m-%d %H:%M"),
                "footer_left": "安徽大学教务查询 v3.0",
                "footer_right": "AstrBot · AHU",
                **data,
            }
            html = render_template("ahu_card.html", data)
            img_path = await renderer.render_html(html, width=760)
            result = event.image_result(img_path)
            asyncio.create_task(delayed_cleanup(img_path))
            return result
        except Exception as exc:
            logger.warning(f"AHU card render failed, fallback to text: {exc}")
            return self._text_result(event, fallback_text)

    async def _status_card(self, event: AstrMessageEvent, title: str, text: str, badge_class: str = ""):
        badge = {"good": "完成", "warn": "提示", "bad": "失败"}.get(badge_class, "信息")
        return await self._card_result(event, {
            "title": title,
            "subtitle": text,
            "metrics": [],
            "sections": [{
                "title": "状态",
                "items": [{"title": text, "badge": badge, "badge_class": badge_class, "meta": []}],
            }],
        }, text)

    def _schedule_target(self, arg: str | None, current_week: int | None) -> tuple[int | None, int | None, str]:
        arg = arg or "今天"
        if arg in ("今天", "明天"):
            week = current_week
            weekday = target_weekday(arg)
            week_text = f"第{week}周" if week else "当前周"
            return week, weekday, f"{week_text}{arg}"
        if arg == "本周":
            return current_week, None, f"第{current_week}周" if current_week else "本周"
        week_match = re.match(r"第?(\d{1,2})周", arg)
        if week_match:
            week = int(week_match.group(1))
            return week, None, f"第{week}周"
        return current_week, target_weekday("今天"), "今天"


def _bind_hint() -> str:
    return "你还没有绑定安大账号，请发送：绑定安大 学号 密码"


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, AhuError):
        return str(exc)
    text = str(exc)
    return text or exc.__class__.__name__


def _dash(value: Any) -> str:
    return str(value) if value is not None else "--"


def _weekday_text(value: int) -> str:
    return {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}.get(value, str(value))


def _grade_badge_class(score: Any) -> str:
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "warn" if score in (None, "", "--") else "good"
    if value < 60:
        return "bad"
    if value >= 90:
        return "good"
    return ""

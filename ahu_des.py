"""AHU CAS DES encoder ported from Ahu_Plus DES.kt.

The university CAS page uses the legacy `strEnc(username + password + lt,
"1", "2", "3")` algorithm from des.js. This is not Python's standard DES
block mode, so keep the bit-level implementation local.
"""

from __future__ import annotations


def str_enc(data: str, first_key: str | None, second_key: str | None, third_key: str | None) -> str:
    if not data:
        return ""

    first_key_bt = get_key_bytes(first_key) if first_key else []
    second_key_bt = get_key_bytes(second_key) if second_key else []
    third_key_bt = get_key_bytes(third_key) if third_key else []

    enc_data: list[str] = []
    iterator, remainder = divmod(len(data), 4)
    for i in range(iterator):
        enc_data.append(_bt64_to_hex(_do_encrypt(_str_to_bt(data[i * 4 : i * 4 + 4]), first_key_bt, second_key_bt, third_key_bt)))
    if remainder:
        enc_data.append(_bt64_to_hex(_do_encrypt(_str_to_bt(data[iterator * 4 :]), first_key_bt, second_key_bt, third_key_bt)))
    return "".join(enc_data)


def get_key_bytes(key: str | None) -> list[list[int]]:
    if not key:
        return []
    result: list[list[int]] = []
    iterator, remainder = divmod(len(key), 4)
    for i in range(iterator):
        result.append(_str_to_bt(key[i * 4 : i * 4 + 4]))
    if remainder:
        result.append(_str_to_bt(key[iterator * 4 :]))
    return result


def _do_encrypt(bt: list[int], first: list[list[int]], second: list[list[int]], third: list[list[int]]) -> list[int]:
    temp = bt
    for key in first:
        temp = _enc(temp, key)
    for key in second:
        temp = _enc(temp, key)
    for key in third:
        temp = _enc(temp, key)
    return temp


def _str_to_bt(text: str) -> list[int]:
    bt = [0] * 64
    for i in range(4):
        code = ord(text[i]) if i < len(text) else 0
        for j in range(16):
            bt[16 * i + j] = (code >> (15 - j)) & 1
    return bt


def _bt64_to_hex(byte_data: list[int]) -> str:
    return "".join(hex(int("".join(str(bit) for bit in byte_data[i * 4 : i * 4 + 4]), 2))[2:].upper() for i in range(16))


def _box_binary(i: int) -> str:
    return format(i if 0 <= i <= 15 else 0, "04b")


def _enc(data_byte: list[int], key_byte: list[int]) -> list[int]:
    keys = _generate_keys(key_byte)
    ip_byte = _init_permute(data_byte)
    ip_left = ip_byte[:32]
    ip_right = ip_byte[32:]

    for i in range(16):
        temp_left = ip_left[:]
        ip_left = ip_right[:]
        temp_right = _xor(_p_permute(_s_box_permute(_xor(_expand_permute(ip_right), keys[i]))), temp_left)
        ip_right = temp_right[:]

    final_data = ip_right + ip_left
    return _finally_permute(final_data)


def _generate_keys(key_byte: list[int]) -> list[list[int]]:
    key = [0] * 56
    keys = [[0] * 48 for _ in range(16)]
    loop = [1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1]

    for i in range(7):
        for j in range(8):
            key[i * 8 + j] = key_byte[8 * (7 - j) + i]

    for i in range(16):
        for _ in range(loop[i]):
            temp_left = key[0]
            temp_right = key[28]
            for k in range(27):
                key[k] = key[k + 1]
                key[28 + k] = key[29 + k]
            key[27] = temp_left
            key[55] = temp_right

        temp_key = [0] * 48
        indices = [
            13, 16, 10, 23, 0, 4, 2, 27, 14, 5, 20, 9,
            22, 18, 11, 3, 25, 7, 15, 6, 26, 19, 12, 1,
            40, 51, 30, 36, 46, 54, 29, 39, 50, 44, 32, 47,
            43, 48, 38, 55, 33, 52, 45, 41, 49, 35, 28, 31,
        ]
        for m, idx in enumerate(indices):
            temp_key[m] = key[idx]
        keys[i] = temp_key
    return keys


def _init_permute(original_data: list[int]) -> list[int]:
    ip_byte = [0] * 64
    m, n = 1, 0
    for i in range(4):
        for offset, j in enumerate(range(7, -1, -1)):
            ip_byte[i * 8 + offset] = original_data[j * 8 + m]
            ip_byte[i * 8 + offset + 32] = original_data[j * 8 + n]
        m += 2
        n += 2
    return ip_byte


def _expand_permute(right_data: list[int]) -> list[int]:
    ep_byte = [0] * 48
    for i in range(8):
        ep_byte[i * 6 + 0] = right_data[31] if i == 0 else right_data[i * 4 - 1]
        ep_byte[i * 6 + 1] = right_data[i * 4 + 0]
        ep_byte[i * 6 + 2] = right_data[i * 4 + 1]
        ep_byte[i * 6 + 3] = right_data[i * 4 + 2]
        ep_byte[i * 6 + 4] = right_data[i * 4 + 3]
        ep_byte[i * 6 + 5] = right_data[0] if i == 7 else right_data[i * 4 + 4]
    return ep_byte


def _xor(byte_one: list[int], byte_two: list[int]) -> list[int]:
    return [a ^ b for a, b in zip(byte_one, byte_two)]


def _s_box_permute(expand_byte: list[int]) -> list[int]:
    s_boxes = [
        [[14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7], [0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8], [4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0], [15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13]],
        [[15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10], [3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5], [0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15], [13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9]],
        [[10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8], [13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1], [13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7], [1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12]],
        [[7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15], [13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9], [10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4], [3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14]],
        [[2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9], [14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6], [4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14], [11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3]],
        [[12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11], [10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8], [9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6], [4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13]],
        [[4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1], [13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6], [1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2], [6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12]],
        [[13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7], [1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2], [7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8], [2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11]],
    ]

    s_box_byte = [0] * 32
    for m in range(8):
        i = expand_byte[m * 6] * 2 + expand_byte[m * 6 + 5]
        j = expand_byte[m * 6 + 1] * 8 + expand_byte[m * 6 + 2] * 4 + expand_byte[m * 6 + 3] * 2 + expand_byte[m * 6 + 4]
        binary = _box_binary(s_boxes[m][i][j])
        for n in range(4):
            s_box_byte[m * 4 + n] = int(binary[n])
    return s_box_byte


def _p_permute(s_box_byte: list[int]) -> list[int]:
    indices = [
        15, 6, 19, 20, 28, 11, 27, 16, 0, 14, 22, 25, 4, 17, 30, 9,
        1, 7, 23, 13, 31, 26, 2, 8, 18, 12, 29, 5, 21, 10, 3, 24,
    ]
    return [s_box_byte[i] for i in indices]


def _finally_permute(end_byte: list[int]) -> list[int]:
    indices = [
        39, 7, 47, 15, 55, 23, 63, 31, 38, 6, 46, 14, 54, 22, 62, 30,
        37, 5, 45, 13, 53, 21, 61, 29, 36, 4, 44, 12, 52, 20, 60, 28,
        35, 3, 43, 11, 51, 19, 59, 27, 34, 2, 42, 10, 50, 18, 58, 26,
        33, 1, 41, 9, 49, 17, 57, 25, 32, 0, 40, 8, 48, 16, 56, 24,
    ]
    return [end_byte[i] for i in indices]


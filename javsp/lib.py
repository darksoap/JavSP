"""用来组织不需要依赖任何自定义类型的功能函数"""

import os
import re
import sys
from pathlib import Path

__all__ = ["re_escape", "resource_path", "strftime_to_minutes", "detect_special_attr", "prompt", "same_file"]


_special_chars_map = {i: "\\" + chr(i) for i in b"()[]{}?*+|^$\\."}


def re_escape(s: str) -> str:
    """用来对字符串进行转义，以将转义后的字符串用于构造正则表达式"""
    pattern = s.translate(_special_chars_map)
    return pattern


def resource_path(path: str) -> str:
    """获取一个随代码打包的文件在解压后的路径"""
    if getattr(sys, "frozen", False):
        base_path = os.path.dirname(sys.executable)
        return os.path.join(base_path, path)
    else:
        path_joined = Path(__file__).parent.parent / path
        return str(path_joined)


def strftime_to_minutes(s: str) -> int:
    """将HH:MM:SS或MM:SS的时长转换为分钟数返回

    Args:
        s (str): HH:MM:SS or MM:SS

    Returns:
        [int]: 取整后的分钟数
    """
    items = list(map(int, s.split(":")))
    if len(items) == 2:
        minutes = items[0] + round(items[1] / 60)
    elif len(items) == 3:
        minutes = items[0] * 60 + items[1] + round(items[2] / 60)
    else:
        raise ValueError(f"无法将字符串'{s}'转换为分钟")
    return minutes


_PATTERN = re.compile(r"(uncen(sor(ed)?)?([- _\s]*leak(ed)?)?|[无無][码碼](流出|破解))", flags=re.I)


def detect_special_attr(filepath: str, avid: str = None) -> str:
    """通过文件名检测影片是否有特殊属性（内嵌字幕、无码流出/破解）

    Returns:
        [str]: '', 'U', 'C', 'UC'
    """
    result = ""
    base = os.path.splitext(os.path.basename(filepath))[0].upper()
    # 尝试使用正则匹配
    match = _PATTERN.search(base)
    if match:
        result += "U"
    # 尝试匹配-C/-U/-UC后缀的影片
    postfix = base.split("-")[-1]
    if postfix in ("U", "C", "UC", "CH"):
        result += "C" if postfix == "CH" else postfix
    elif avid:
        pattern_str = re.sub(r"[_-]", "[_-]*", avid) + r"(UC|U|C|CH)\b"
        match = re.search(pattern_str, base, flags=re.I)
        if match:
            attr = match.group(1)
            result += "C" if attr.upper() == "CH" else attr
    # 最终格式化
    result = "".join(sorted(set(result), reverse=True))
    return result


def same_file(a: str, b: str) -> bool:
    """判断两个路径是否指向同一个文件（同一路径，或同一 inode 的硬链接）

    任一路径不存在时返回 False。预检用它区分"文件已在目标位置"与"目标被别的
    文件占用"，移动阶段用它跳过无需移动的文件，两处必须保持一致，否则会出现
    预检放行、移动时却报 FileExistsError 的矛盾。
    """
    try:
        return os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b)
    except OSError:
        return False


def prompt(message: str, what: str) -> str:
    """交互式输入提示，非交互模式下直接退出"""
    from javsp.config import Cfg

    if Cfg().other.interactive:
        return input(message)
    else:
        print(f"缺少{what}")
        exit(1)


if __name__ == "__main__":
    print(detect_special_attr("ipx-177cd1.mp4", "IPX-177"))

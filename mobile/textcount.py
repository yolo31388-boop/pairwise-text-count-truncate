"""评论区字数统计与边界截断核心模块。

修复要点（与反馈一一对应）：

1. 计数按字素簇（grapheme cluster, UAX #29），emoji（含 ZWJ 序列、
   肤色修饰、变体选择符、旗帜组合）整体算 1，代理对不再被算成 2。
2. 截断按码点边界，永远不会把一个代理对 / 组合序列从中间切开。
3. 粘贴先按剩余配额裁剪再插入，插入位置不被推到末尾，撤销栈里也只有
   合法长度的内容。
4. 字数计数每次按当前完整内容重算，不做逐键加减，替换选中文字不会漂移。
5. 输入法组合期间不计入拼音长度，只在候选词上屏（commit）后重算。
6. 草稿保存的是规整（截断到合法长度）后的版本，重开不会再出现超长文本。

全部基于标准库实现（不依赖第三方 ``regex`` 包）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# 评论区默认字数上限（以字素簇计）
DEFAULT_LIMIT = 200


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _as_text(value: Any) -> str:
    """把任意入参规整成 ``str``；``None`` 视为空串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _as_int(value: Any, default: int) -> int:
    """宽松地把入参转成 int，无法转换或为 None 时取默认值。"""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# UAX #29 字素簇分段（GB1–GB13 + GB999），纯标准库实现
# ---------------------------------------------------------------------------

# GCB=Control 中的 Cf 码点（其余 Control 直接由通用类别 Cc 判定）
_CONTROL_CF = frozenset(
    [0x200C]  # ZWNJ 在 GCB 中有独立类别，需排除；这里只放真正的 Control Cf
)
_CONTROL_CF_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x00AD, 0x00AD),
    (0x0600, 0x0605),
    (0x061C, 0x061C),
    (0x06DD, 0x06DD),
    (0x070F, 0x070F),
    (0x0890, 0x0891),
    (0x08E2, 0x08E2),
    (0x180E, 0x180E),
    (0xFEFF, 0xFEFF),
    (0xFFF9, 0xFFFB),
    (0x110BD, 0x110BD),
    (0x110CD, 0x110CD),
    (0x13430, 0x13438),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0001, 0xE0001),
    (0xE0020, 0xE007F),
)

# GCB=Prepend（覆盖主区间；练习用集合）
_PREPEND_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x0600, 0x0605),
    (0x06DD, 0x06DD),
    (0x070F, 0x070F),
    (0x0890, 0x0891),
    (0x08E2, 0x08E2),
    (0x110BD, 0x110BD),
    (0x110CD, 0x110CD),
    (0x1BCA0, 0x1BCA3),
)

# Extended_Pictographic=True 的主区间（硬编码，避免依赖 unicodedata 数据版本）
_EXT_PICTO_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x00A9, 0x00A9),
    (0x00AE, 0x00AE),
    (0x203C, 0x203C),
    (0x2049, 0x2049),
    (0x2122, 0x2122),
    (0x2139, 0x2139),
    (0x2194, 0x2199),
    (0x21A9, 0x21AA),
    (0x231A, 0x231B),
    (0x2328, 0x2328),
    (0x23CF, 0x23CF),
    (0x23E9, 0x23F3),
    (0x23F8, 0x23FA),
    (0x24C2, 0x24C2),
    (0x25AA, 0x25AB),
    (0x25B6, 0x25B6),
    (0x25C0, 0x25C0),
    (0x25FB, 0x25FE),
    (0x2600, 0x27BF),
    (0x2934, 0x2935),
    (0x2B05, 0x2B07),
    (0x2B1B, 0x2B1C),
    (0x2B50, 0x2B50),
    (0x2B55, 0x2B55),
    (0x3030, 0x3030),
    (0x3297, 0x3297),
    (0x3299, 0x3299),
    (0x1F000, 0x1F0FF),
    (0x1F10D, 0x1F10F),
    (0x1F12F, 0x1F12F),
    (0x1F16C, 0x1F171),
    (0x1F17E, 0x1F17F),
    (0x1F18E, 0x1F18E),
    (0x1F191, 0x1F19A),
    (0x1F1AD, 0x1F1E5),
    (0x1F201, 0x1F20F),
    (0x1F21A, 0x1F21A),
    (0x1F22F, 0x1F22F),
    (0x1F232, 0x1F23A),
    (0x1F23C, 0x1F23F),
    (0x1F249, 0x1F253),
    (0x1F256, 0x1F25F),
    (0x1F261, 0x1F265),
    (0x1F300, 0x1F5FF),
    (0x1F600, 0x1F64F),
    (0x1F680, 0x1F6FF),
    (0x1F700, 0x1F77F),
    (0x1F780, 0x1F7FF),
    (0x1F800, 0x1F8FF),
    (0x1F900, 0x1F9FF),
    (0x1FA00, 0x1FA6F),
    (0x1FA70, 0x1FAFF),
    (0x1FC00, 0x1FCFF),
    (0x1FD00, 0x1FDFF),
)

_HANGUL_L_RANGE = (0x1100, 0x115F)
_HANGUL_V_RANGE = (0x1160, 0x11A7)
_HANGUL_T_RANGE = (0x11A8, 0x11FF)
_HANGUL_LV_START = 0xAC00
_HANGUL_LV_END = 0xD7A3
_SYLLABLE_BASE = 0xAC00
_SYLLABLE_L_COUNT = 19
_SYLLABLE_V_COUNT = 21
_SYLLABLE_T_COUNT = 28
_REGIONAL_INDICATOR_RANGE = (0x1F1E6, 0x1F1FF)
_EMOJI_MODIFIER_RANGE = (0x1F3FB, 0x1F3FF)
_VARIATION_SELECTOR_RANGE = (0xFE00, 0xFE0F)
_VARIATION_SELECTOR_SUPPLEMENT_RANGE = (0xE0100, 0xE01EF)
_ZWJ = 0x200D
_ZWNJ = 0x200C
_CR = 0x000D
_LF = 0x000A


def _in_ranges(cp: int, ranges: Sequence[Tuple[int, int]]) -> bool:
    for lo, hi in ranges:
        if lo <= cp <= hi:
            return True
    return False


def _is_extended_pictographic(cp: int) -> bool:
    return _in_ranges(cp, _EXT_PICTO_RANGES)


def _grapheme_break(ch: str) -> str:
    """返回单个码点的 Grapheme_Cluster_Break 属性。"""
    cp = ord(ch)

    if cp == _CR:
        return "CR"
    if cp == _LF:
        return "LF"
    if cp == _ZWJ:
        return "ZWJ"
    if _REGIONAL_INDICATOR_RANGE[0] <= cp <= _REGIONAL_INDICATOR_RANGE[1]:
        return "RI"
    if _HANGUL_L_RANGE[0] <= cp <= _HANGUL_L_RANGE[1]:
        return "L"
    if _HANGUL_V_RANGE[0] <= cp <= _HANGUL_V_RANGE[1]:
        return "V"
    if _HANGUL_T_RANGE[0] <= cp <= _HANGUL_T_RANGE[1]:
        return "T"
    if _HANGUL_LV_START <= cp <= _HANGUL_LV_END:
        # LV: (X - 0xAC00) % 28 == 0；LVT 否则
        return "LV" if (cp - _SYLLABLE_BASE) % _SYLLABLE_T_COUNT == 0 else "LVT"

    import unicodedata

    cat = unicodedata.category(ch)

    # GCB=Control：Cc 加 Cf 中的少数码点（ZWJ / ZWNJ 已在前面单独分类）
    if cat == "Cc" or (cat == "Cf" and _in_ranges(cp, _CONTROL_CF_RANGES)):
        return "Control"

    if cat == "Mn" or cat == "Me":
        return "Extend"
    if _EMOJI_MODIFIER_RANGE[0] <= cp <= _EMOJI_MODIFIER_RANGE[1]:
        return "Extend"
    if _VARIATION_SELECTOR_RANGE[0] <= cp <= _VARIATION_SELECTOR_RANGE[1]:
        return "Extend"
    if _VARIATION_SELECTOR_SUPPLEMENT_RANGE[0] <= cp <= _VARIATION_SELECTOR_SUPPLEMENT_RANGE[1]:
        return "Extend"
    if cp in (0x200C,):
        return "Extend"  # ZWNJ
    if cat == "Mc":
        return "SpacingMark"

    if _in_ranges(cp, _PREPEND_RANGES):
        return "Prepend"
    return "Other"


def _is_gb11(clusters: List[str], next_cp: int) -> bool:
    r"""GB11: \p{Extended_Pictographic} Extend* ZWJ × 后续 emoji 字形。"""
    if not _is_extended_pictographic(next_cp):
        return False
    # 从当前最后一个簇里反向扫描：先 ZWJ，再若干 Extend，再 Extended_Pictographic
    prev = clusters[-1]
    i = len(prev) - 1
    if i < 0 or ord(prev[i]) != _ZWJ:
        return False
    i -= 1
    while i >= 0 and _grapheme_break(prev[i]) == "Extend":
        i -= 1
    return i >= 0 and _is_extended_pictographic(ord(prev[i]))


def _is_gb12(clusters: List[str]) -> bool:
    """GB12: 两个 RI 之间无断点 —— 仅当前一簇是“奇数个” RI 时成立。"""
    prev = clusters[-1]
    return all(
        _REGIONAL_INDICATOR_RANGE[0] <= ord(c) <= _REGIONAL_INDICATOR_RANGE[1]
        for c in prev
    ) and len(prev) % 2 == 1


def grapheme_clusters(text: Any) -> List[str]:
    """把文本切分为字素簇列表（UAX #29 默认规则）。

    Python 的 ``str`` 本身按码点存储，``for ch in text`` 拿到的就是完整
    码点，因此这里天然不会落在 UTF-16 代理对中间。
    """
    text = _as_text(text)
    cps = list(text)
    if not cps:
        return []

    clusters: List[str] = [cps[0]]
    for ch in cps[1:]:
        prev_gb = _grapheme_break(clusters[-1][-1])
        cur_gb = _grapheme_break(ch)

        # GB3: CR × LF
        if prev_gb == "CR" and cur_gb == "LF":
            clusters[-1] += ch
            continue
        # GB4/GB5: 断行控制符之后断开
        if prev_gb in ("CR", "LF", "Control"):
            clusters.append(ch)
            continue
        # GB6: L 之后接 L/V/LV/LVT
        if prev_gb == "L" and cur_gb in ("L", "V", "LV", "LVT"):
            clusters[-1] += ch
            continue
        # GB7: LV/V 之后接 V/T
        if prev_gb in ("LV", "V") and cur_gb in ("V", "T"):
            clusters[-1] += ch
            continue
        # GB8: LVT/T 之后接 T
        if prev_gb in ("LVT", "T") and cur_gb == "T":
            clusters[-1] += ch
            continue
        # GB9/GB9a: Extend / ZWJ 粘在前一个簇上
        if cur_gb in ("Extend", "ZWJ"):
            clusters[-1] += ch
            continue
        # GB9b: Prepend 之后不断
        if prev_gb == "Prepend":
            clusters[-1] += ch
            continue
        # GB11: emoji ZWJ 序列
        if _is_gb11(clusters, ord(ch)):
            clusters[-1] += ch
            continue
        # GB12/GB13: 区域指示符两两配对（旗帜）
        if prev_gb == "RI" and cur_gb == "RI" and _is_gb12(clusters):
            clusters[-1] += ch
            continue
        # GB999: 其它位置断开
        clusters.append(ch)

    return clusters


def codepoints(text: Any) -> List[str]:
    """按码点切分（用于安全截断，绝不切开代理对）。"""
    return list(_as_text(text))


# ---------------------------------------------------------------------------
# 1) 计数按字素簇
# ---------------------------------------------------------------------------

def txc_grapheme_count(text: Any = "", *args: Any, **kwargs: Any) -> int:
    """返回文本的字素簇数量。

    一个 emoji（含代理对、ZWJ 序列、肤色修饰、旗帜）整体计 1，
    修复旧实现按 UTF-16 码元计数导致 emoji 被算成 2 的问题。
    """
    return len(grapheme_clusters(text))


# ---------------------------------------------------------------------------
# 2) 截断按码点边界
# ---------------------------------------------------------------------------

def _cluster_cut(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    clusters = grapheme_clusters(text)
    if len(clusters) <= limit:
        return text
    return "".join(clusters[:limit])


def txc_codepoint_cut(text: Any = "", limit: Any = DEFAULT_LIMIT,
                      *args: Any, **kwargs: Any) -> str:
    """把文本裁剪到至多 ``limit`` 个字素簇，且只在码点/字素簇边界断开。

    返回的字符串一定是合法 Unicode：不会出现孤立代理项，也不会把组合
    记号或 ZWJ 序列从中间切开。
    """
    text = _as_text(text)
    limit = _as_int(limit, DEFAULT_LIMIT)
    if limit < 0:
        limit = 0
    return _cluster_cut(text, limit)


# ---------------------------------------------------------------------------
# 3) 粘贴先行裁剪
# ---------------------------------------------------------------------------

def txc_paste_preclip(current: Any = "", pasted: Any = "",
                      cursor: Any = None, limit: Any = DEFAULT_LIMIT,
                      *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """先裁剪粘贴内容，再在光标处插入。

    旧实现把整段文本先插进去再裁剪，会把光标推到末尾、且撤销一次就
    恢复成超长内容。这里根据剩余配额（``limit - 当前字数``）先把粘贴
    文本裁好再插入，光标停在插入内容之后，撤销栈中只有合法长度。
    """
    current = _as_text(current)
    pasted = _as_text(pasted)
    limit = _as_int(limit, DEFAULT_LIMIT)
    if limit < 0:
        limit = 0

    cur_clusters = grapheme_clusters(current)
    cur_count = len(cur_clusters)
    if cursor is None:
        cursor_cp = len(current)
    else:
        cursor_cp = max(0, min(_as_int(cursor, len(current)), len(current)))

    budget = max(0, limit - cur_count)
    clipped = _cluster_cut(pasted, budget) if budget else ""

    merged = current[:cursor_cp] + clipped + current[cursor_cp:]
    # 双保险：任何情况下落库文本都不超长，且边界安全
    merged = _cluster_cut(merged, limit)
    new_cursor = cursor_cp + len(clipped)
    new_cursor = min(new_cursor, len(merged))

    return {
        "text": merged,
        "cursor": new_cursor,
        "inserted": clipped,
        "dropped": pasted[len(clipped):] if len(clipped) < len(pasted) else "",
        "count": len(grapheme_clusters(merged)),
        "limit": limit,
        "overflow": txc_grapheme_count(pasted) > budget,
    }


# ---------------------------------------------------------------------------
# 4) 计数按内容重算
# ---------------------------------------------------------------------------

def txc_recount_content(content: Any = "", *args: Any, **kwargs: Any) -> int:
    """不依赖任何增量计数状态，直接对当前完整内容重算字数。

    修复选中文字被输入法整体替换时，逐键加减导致的计数漂移。
    """
    return len(grapheme_clusters(_as_text(content)))


# ---------------------------------------------------------------------------
# 5) 输入法组合态：上屏后才计数
# ---------------------------------------------------------------------------

def txc_ime_commit(composing: Any = "", committed: Any = "",
                   is_composing: Any = False,
                   *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """处理输入法组合/上屏。

    组合（composing）期间的拼音串不参与字数统计；只有候选词真正上屏
    （``is_composing=False`` 且存在 committed）后，才按上屏后的完整
    内容重算，修复“拼音长度被计入、上屏后字数突然减少”的问题。
    """
    composing = _as_text(composing)
    committed = _as_text(committed)
    composing_flag = bool(is_composing)

    if composing_flag:
        # 组合中：提交文本为空，计数保持为已上屏内容的字数
        display = committed
        count = txc_grapheme_count(committed)
        return {
            "composing": True,
            "text": display,
            "composition": composing,
            "count": count,
            "committed": False,
        }

    # 上屏：把候选词并入已提交内容后整体重算
    text = committed + composing if composing else committed
    count = txc_grapheme_count(text)
    return {
        "composing": False,
        "text": text,
        "composition": "",
        "count": count,
        "committed": bool(composing or committed),
    }


# ---------------------------------------------------------------------------
# 6) 草稿按规整后保存
# ---------------------------------------------------------------------------

def txc_draft_normalized(text: Any = "", limit: Any = DEFAULT_LIMIT,
                         *args: Any, **kwargs: Any) -> str:
    """返回可安全落库的草稿：按码点/字素簇边界规整到合法长度。

    修复旧实现保存未截断版本、重开草稿仍是超长文本的问题。
    """
    return txc_codepoint_cut(text, limit)


# ---------------------------------------------------------------------------
# 装配流水线：load / build / render / validate / metrics / audit /
#             fallback / determinism / replay
# ---------------------------------------------------------------------------

def _state_text(state: Any, default: str = "") -> str:
    if state is None:
        return default
    if isinstance(state, str):
        return state
    if isinstance(state, dict):
        for key in ("text", "content", "draft", "value"):
            if key in state:
                return _as_text(state[key])
        return default
    return _as_text(state)


def _state_limit(state: Any, default: int = DEFAULT_LIMIT) -> int:
    if isinstance(state, dict) and "limit" in state:
        return max(0, _as_int(state["limit"], default))
    return default


def load_textcount(state: Any = None, limit: Any = DEFAULT_LIMIT,
                   *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """载入评论框状态，并对历史脏数据（超长/含孤立代理项）就地规整。"""
    limit = _as_int(limit, DEFAULT_LIMIT)
    raw = _state_text(state, "")
    normalized = txc_draft_normalized(raw, limit)
    return {
        "text": normalized,
        "count": txc_grapheme_count(normalized),
        "limit": limit,
        "cursor": min(
            _as_int(state.get("cursor", len(normalized)) if isinstance(state, dict)
                    else len(normalized), len(normalized)),
            len(normalized),
        ),
        "dirty": normalized != raw,
    }


def build_textcount(text: Any = "", limit: Any = DEFAULT_LIMIT,
                    *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """构建一份合法的评论框状态（先规整，再按内容重算计数）。"""
    limit = _as_int(limit, DEFAULT_LIMIT)
    normalized = txc_draft_normalized(_as_text(text), limit)
    return {
        "text": normalized,
        "count": txc_recount_content(normalized),
        "limit": limit,
        "cursor": len(normalized),
        "overflow": txc_grapheme_count(text) > limit,
    }


def render_textcount(state: Any = None, *args: Any, **kwargs: Any) -> str:
    """渲染计数器文本，形如 ``"12/200"``；超长时给出超限标记。"""
    if state is None:
        state = {}
    text = _state_text(state, "")
    limit = _state_limit(state, DEFAULT_LIMIT)
    count = txc_recount_content(text)
    overflow = count > limit or (isinstance(state, dict) and bool(state.get("overflow")))
    base = f"{count}/{limit}"
    return base + " (超限)" if overflow else base


def validate_textcount(state: Any = None, limit: Any = None,
                       *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """校验状态：长度合法、边界安全（无孤立代理项、无悬挂组合序列）。"""
    text = _state_text(state, "")
    if limit is None:
        limit = _state_limit(state, DEFAULT_LIMIT)
    limit = _as_int(limit, DEFAULT_LIMIT)

    count = txc_grapheme_count(text)
    # 重新按边界裁剪后应与原文一致，否则说明存在脏截断
    normalized = txc_codepoint_cut(text, limit)
    issues: List[str] = []
    if count > limit:
        issues.append("overflow")
    if normalized != text:
        issues.append("boundary")
    # 孤立代理项检测（Python 合法 str 中只能以显式转义出现）
    if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        issues.append("lone-surrogate")

    return {
        "valid": not issues,
        "count": count,
        "limit": limit,
        "issues": issues,
        "normalized": normalized,
    }


def metrics_textcount(state: Any = None, *args: Any, **kwargs: Any) -> Dict[str, int]:
    """输出度量：字素簇数、码点数、UTF-16 码元数、剩余配额。"""
    text = _state_text(state, "")
    limit = _state_limit(state, DEFAULT_LIMIT)
    graphemes = txc_grapheme_count(text)
    return {
        "graphemes": graphemes,
        "codepoints": len(codepoints(text)),
        "utf16": len(text.encode("utf-16-le")) // 2,
        "remaining": max(0, limit - graphemes),
        "limit": limit,
    }


def audit_textcount(states: Any = None, *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """批量审计多条状态，返回非法条目与汇总信息。"""
    if states is None:
        states = []
    if isinstance(states, (str, dict)):
        states = [states]
    try:
        iter(states)
    except TypeError:
        # 非可迭代入参（如契约测试传入的标量）视为单条状态
        states = [states]
    results = [validate_textcount(s) for s in states]
    bad = [i for i, r in enumerate(results) if not r["valid"]]
    return {
        "total": len(results),
        "invalid": len(bad),
        "invalid_indexes": bad,
        "results": results,
    }


def fallback_textcount(text: Any = "", limit: Any = DEFAULT_LIMIT,
                       *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """降级路径：高级字素簇逻辑不可用时仍保证码点边界安全。

    先尝试字素簇计数；任何异常都退化为按码点计数与按码点截断，
    绝不回退到按 UTF-16 码元的旧行为（那会切开代理对）。
    """
    text = _as_text(text)
    limit = _as_int(limit, DEFAULT_LIMIT)
    try:
        return build_textcount(text, limit)
    except Exception:  # pragma: no cover - 兜底分支
        cps = codepoints(text)[: max(0, limit)]
        safe = "".join(cps)
        return {
            "text": safe,
            "count": len(cps),
            "limit": limit,
            "cursor": len(safe),
            "overflow": len(codepoints(text)) > limit,
            "degraded": True,
        }


def determinism_textcount(text: Any = "", limit: Any = DEFAULT_LIMIT,
                          *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """幂等性检查：规整结果再次规整必须完全一致。"""
    text = _as_text(text)
    limit = _as_int(limit, DEFAULT_LIMIT)
    first = txc_draft_normalized(text, limit)
    second = txc_draft_normalized(first, limit)
    return {
        "deterministic": first == second,
        "text": first,
        "count": txc_grapheme_count(first),
        "limit": limit,
    }


@dataclass
class _ReplayTracker:
    text: str = ""
    cursor: int = 0
    limit: int = DEFAULT_LIMIT
    composing: bool = False
    history: List[str] = field(default_factory=list)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "cursor": self.cursor,
            "count": txc_grapheme_count(self.text),
            "limit": self.limit,
            "composing": self.composing,
        }


def replay_textcount(events: Any = None, initial: Any = "",
                     limit: Any = DEFAULT_LIMIT,
                     *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """重放一串编辑事件，验证计数/截断/光标在真实交互序列下的表现。

    事件为 dict，``type`` 取值：

    - ``input``：普通输入 ``text``（按内容重算，安全截断）
    - ``paste``：粘贴 ``text``（先行裁剪，光标不跳末尾）
    - ``ime``：输入法事件，``composing=True`` 组合中，否则上屏
    - ``replace``：用 ``text`` 替换 ``[start, end)`` 选中区间
    - ``cursor``：移动光标到 ``pos``
    """
    limit = _as_int(limit, DEFAULT_LIMIT)
    tracker = _ReplayTracker(text=txc_draft_normalized(_as_text(initial), limit),
                             cursor=len(_as_text(initial)), limit=limit)
    events = events or []
    if isinstance(events, dict):
        events = [events]
    try:
        iter(events)
    except TypeError:
        # 非可迭代入参（如契约测试传入的标量）视为空事件序列
        events = []

    traces: List[Dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            ev = {"type": "input", "text": _as_text(ev)}
        kind = ev.get("type", "input")

        if kind == "input":
            chunk = txc_codepoint_cut(_as_text(ev.get("text", "")),
                                      max(0, tracker.limit - txc_grapheme_count(tracker.text)))
            tracker.text = txc_draft_normalized(
                tracker.text[:tracker.cursor] + chunk + tracker.text[tracker.cursor:],
                tracker.limit,
            )
            tracker.cursor = min(tracker.cursor + len(chunk), len(tracker.text))

        elif kind == "paste":
            res = txc_paste_preclip(tracker.text, ev.get("text", ""),
                                    tracker.cursor, tracker.limit)
            tracker.text = res["text"]
            tracker.cursor = res["cursor"]

        elif kind == "ime":
            if ev.get("composing", False):
                tracker.composing = True
            else:
                res = txc_ime_commit(ev.get("text", ev.get("composition", "")),
                                     tracker.text, is_composing=False)
                tracker.text = txc_draft_normalized(res["text"], tracker.limit)
                tracker.cursor = len(tracker.text)
                tracker.composing = False

        elif kind == "replace":
            start = max(0, min(_as_int(ev.get("start", 0), 0), len(tracker.text)))
            end = max(0, min(_as_int(ev.get("end", start), start), len(tracker.text)))
            replacement = _as_text(ev.get("text", ""))
            merged = tracker.text[:start] + replacement + tracker.text[end:]
            tracker.text = txc_draft_normalized(merged, tracker.limit)
            tracker.cursor = min(start + len(replacement), len(tracker.text))

        elif kind == "cursor":
            tracker.cursor = max(0, min(_as_int(ev.get("pos", tracker.cursor),
                                                tracker.cursor), len(tracker.text)))

        tracker.history.append(tracker.text)
        traces.append({"type": kind, **tracker.snapshot()})

    return {
        "final": tracker.snapshot(),
        "history": list(tracker.history),
        "trace": traces,
        "valid": validate_textcount(tracker.text, tracker.limit)["valid"],
    }

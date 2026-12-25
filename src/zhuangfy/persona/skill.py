"""Local subject selection for one-pass dialogue. Never execute a Skill."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from . import skill_reference as reference
from .packs import ZHUANG_FANGYI_V1

# Match specific subjects only. Generic words such as 技术、模型、事故、管理员
# are common in unrelated everyday conversations.
_SUBJECTS = (
    ("trauma-duty", r"科考站|灾后小庄|牺牲的同伴|武陵.{0,5}(?:灾难|旧事|重建责任)"),
    ("silt-systems", r"息壤|天师桩|天桩|枢壤仪|侵蚀潮|首墩|武陵.{0,8}裂隙"),
    ("relationships", r"弭弗|佩丽卡|葛一朴|李织烟|常沄|彦宁|连晓雾|陈千语|"
                      r"你(?:和|与|跟)管理员|管理员(?:和|与|跟)你|你和谁共事|你(?:的)?同僚|"
                      r"(?:武陵|庄方宜|终末地).{0,12}(?:汤汤|大潘|关系|同伴|管理员)"),
    ("hongshan-yan", r"宏山|天师府|炎国|大炎的天师"),
    ("progress", r"北进行动|谈剑堂|战后重建|终末地.{0,12}(?:进度|决战|战后)|武陵.{0,8}战后"),
    ("wuling", r"武陵|清波寨|方兴衢|界石坪|弃剑台|学院梨花大道|竹露"),
    ("zhuang-fangyi", r"(?:你|庄方宜|庄天师|小庄)(?:的|是|有什么|平时|过去|当年|到底是)?"
                      r"(?:谁|什么人|干什么的|做什么的|身份|习惯|经历|身世|故乡|能力|爱好|出身|本名|家乡)|"
                      r"介绍(?:一下|下)?(?:你自己|庄方宜)|孤舟|庄方宜.{0,5}(?:人设|设定)|zhuangfy[-_ ]?skill"),
)
_EXPLICIT = re.compile(r"^/(?:skill|资料)\s+([a-z0-9-]+)(?:\s+|$)", re.I)
_FOLLOWUP = re.compile(r"^(?:那(?:里|边|时|后来|个|他|她|它)|然后呢|后来呢|接着讲|再详细|展开说|继续讲|还有呢)")


@dataclass(frozen=True, slots=True)
class SkillUse:
    text: str = field(repr=False)
    document: str = ""
    context: str = field(default="", repr=False)

    @property
    def marker(self) -> str:
        return self.document if self.context else ("unavailable" if self.document else "")


def fangyi_card(prompt: str) -> bool:
    if not isinstance(prompt, str) or not prompt.strip():
        return False
    stripped = prompt.lstrip()
    pack = ZHUANG_FANGYI_V1.prompt()
    return (stripped == pack or stripped.startswith(pack + "\n") or
            bool(re.match(r"(?:#[^\n]*\n\s*)?你是\s*庄方宜(?:[，。；、\s,.！!]|$)", stripped)))


def _topic(text: str) -> str:
    return next((key for key, pattern in _SUBJECTS if re.search(pattern, text, re.I)), "")


def lookup(text: str, prompt: str, history: list[dict], *, enabled: bool) -> SkillUse:
    """A direct request overrides local matching. One complete named file at most."""
    if not enabled or not fangyi_card(prompt):
        return SkillUse(text)
    if re.search(r"(?:不(?:要|用|必|需要)|别)(?:再)?(?:查(?:阅|找)?|读(?:取)?|用|调用|参考|翻)(?:一下)?"
                 r"(?:庄方宜|角色)?(?:资料|设定|[a-z-]*skill)", text, re.I):
        return SkillUse(text)
    request = _EXPLICIT.match(text)
    if request:
        key = request[1].lower()
        if key not in reference.DOCUMENTS:
            return SkillUse(text)
        text = text[request.end():].strip() or "请介绍" + reference.DOCUMENTS[key][1]
    elif text.lower().startswith(("/skill", "/资料")):
        return SkillUse(text)
    else:
        key = _topic(text)
        if not key and len(text) <= 28 and _FOLLOWUP.search(text):
            previous = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
            match = _EXPLICIT.match(previous)
            key = match[1].lower() if match else _topic(previous)
    if key not in reference.DOCUMENTS:
        return SkillUse(text)
    try:
        item = reference.read_skill_document(key)
        context = reference.skill_context((item,))
    except (OSError, ValueError, RuntimeError):
        context = ""
    return SkillUse(text, key, context)


def availability() -> tuple[bool, int]:
    """Inspect the manifest and filenames only. Contents are retrieved per request."""
    try:
        root = reference.skill_root()
        if not reference.skill_available(root=root):
            return False, 0
        base = root / "references/knowledge"
        count = sum((base / name).is_file() and
                    (base / name).resolve() == root.resolve() / "references/knowledge" / name and
                    0 < (base / name).stat().st_size <= reference.MAX_FILE_BYTES
                    for name, _ in reference.DOCUMENTS.values())
        return True, count
    except (OSError, ValueError, RuntimeError):
        return False, 0

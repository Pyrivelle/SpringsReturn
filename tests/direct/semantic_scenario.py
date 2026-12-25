"""Optional local semantic retrieval checks. No model APIs, chat history reads or memory writes."""
from time import time

from zhuangfy.memory.retrieval import rank
from zhuangfy.memory.store import Note
from zhuangfy.memory.vectors import Encoder


EXAMPLES = (
    ("preference", "以后改叫我小舟。", "称呼 名字 叫法", "称呼"),
    ("preference", "我不喝咖啡，只喝无糖红茶。", "茶饮 咖啡 饮料 点单", "preference/饮料"),
    ("decision", "桌面程序点右上角的关闭时要最小化到托盘。", "关窗口 后台运行 最小化 托盘", "decision/桌面窗口"),
    ("topic", "我们在讨论如何让庄方宜对话时按需回忆。", "记忆系统 Dreaming V3 召回 记忆形成", "topic/记忆升级"),
    ("decision", "SpringsReturn 要把功能从 SenseVoice 分离到插件目录。", "设计结构 插件化 架构重构", "decision/程序目录"),
    ("preference", "我喜欢海蓝色的主题。", "界面配色 主题颜色", "preference/颜色"),
    ("episode", "我们测试过手机 QQ 和桌面私聊共享记录。", "跨端同步 主人 桥接", ""),
    ("fact", "我家有一只橘猫叫团子。", "宠物 猫咪 小动物", "fact/宠物"),
    ("habit", "写代码之前先简要说明改动范围。", "开发沟通 实现步骤", "habit/开发"),
)
QUERIES = {
    0: ["我是谁", "我的昵称是什么"],
    1: ["给我点杯喝的吧。", "我一般喝什么茶？", "我喝咖啡吗？"],
    2: ["关闭以后怎么还在后台？"],
    3: ["我们上次说到的记忆机制是什么？", "Dreaming V3"],
    4: ["插件系统是怎么设计的？", "你建议怎么设计新架构？"],
    5: ["我喜欢什么颜色"],
    6: ["在 QQ 聊的这里能看到吗？", "QQ 的聊天记录是共享的吗？"],
    7: ["我家那只猫的名字是？"],
    None: ["我最喜欢的食物是什么？", "今天气温如何？", "你好！", "蓝色的海洋有多大？",
           "这个功能怎么用", "我喜欢绿色的苹果", "给我画一只白猫", "我喜欢牛奶吗？"],
}


def main():
    now = time()
    notes = [Note(str(i), kind, body, cues, slot, "dream", "active", now - i * 86400, 0, (i+1,), False)
             for i, (kind, body, cues, slot) in enumerate(EXAMPLES)]
    encoder = Encoder()
    total = errors = 0
    for expected, queries in QUERIES.items():
        for text in queries:
            hits = rank(text, notes, encoder)
            if encoder.failed:
                raise SystemExit("需要本地 BGE 中文模型和 memory 可选依赖。")
            first = int(hits[0].id) if hits else None
            total += 1
            if first != expected:
                errors += 1
                print(f"未通过　{text}　预期 {expected}，得到 {first}")
    print(f"本地合成样例通过 {total-errors}/{total} 项。仅验证首条匹配或不召回。")
    return int(errors != 0)


if __name__ == "__main__":
    raise SystemExit(main())

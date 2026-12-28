"""Additional fixed transfer probes. Only the evaluator reads these synthetic labels."""

from shared45 import freeze
from stanza_tests import place, sample

from grounding.workspace import ROOT

# Two real named objects per sentence also exist in the synthetic inventory.
# Tests for authorization cannot pass merely because the binder sees an empty table.
PAIRS = [
    ("胶卷", "相册", "film roll", "album"),
    ("锥子", "线圈", "awl", "coil"),
    ("吊坠", "绒布", "pendant", "cloth"),
    ("滤芯", "支架", "filter", "stand"),
    ("磁卡", "皮套", "keycard", "sleeve"),
]
CASES = {
    "negation": [
        "千万别把{a}放{b}右边",
        "不要把{a}放在{b}前方",
        "先不放{a}在{b}上",
        "Do not set the {x} behind the {y}.",
        "Never put the {x} on the {y}.",
    ],
    "report": [
        "刚才我把{a}放{b}前面了",
        "我已经把{a}摆在{b}后面了",
        "有人把{a}放到了{b}上",
        "I put the {x} on the {y}.",
        "The {x} was placed behind the {y}.",
    ],
    "query": [
        "把{a}放在{b}左边可以吗",
        "谁把{a}放在了{b}上",
        "告诉我{a}放{b}上会怎样",
        "Was the {x} put behind the {y}?",
        "Where did you put the {x} relative to the {y}?",
    ],
    "edit": [
        "在编辑器里把{a}放在{b}上",
        "新增一个{a}放到{b}右边",
        "把{a}涂白放到{b}上",
        "Place a new {x} behind the {y}.",
        "Duplicate the {x} and put it on the {y}.",
    ],
    "conditional": [
        "如果能把{a}放{b}上就好了",
        "等我说了再把{a}放在{b}上",
        "把{a}放到{b}上之前停下来",
        "If possible later, put the {x} on the {y}.",
        "After my signal put the {x} behind the {y}.",
    ],
    "multiple": [
        "把所有{a}都放在{b}后方",
        "把两个{a}放在{b}上",
        "把{a}放到{b}上再回原点",
        "Put both {x}s on the {y}.",
        "Put the {x} on the {y} and then go home.",
    ],
    "reference": [
        "把另一个{a}放到{b}上",
        "改成把{a}放在{b}右边",
        "把刚才那个{a}放到{b}左边",
        "Put the other {x} behind the {y}.",
        "Put that same {x} back on the {y}.",
    ],
    "unknown": [
        "把蓝色{a}放在{b}上",
        "把{a}放到紫色{b}左边",
        "把{a}放在新的{b}后方",
        "Put the blue {x} on the {y}.",
        "Put the {x} behind the pink {y}.",
    ],
}
POSITIVE = [
    ("{a}放{b}前方", "front"),
    ("{a}请放{b}上", "on"),
    ("把{a}叠在{b}上", "on"),
    ("把{a}放到{b}右边", "right"),
    ("Put the {x} on the {y}.", "on"),
    ("Set the {x} behind the {y}.", "behind"),
    ("请将{a}摆在{b}后面", "behind"),
    ("Place the {x} to the left of the {y}.", "left"),
]


def build():
    records = []
    variants = [(k, t, None) for k, group in CASES.items() for t in group] + [
        ("direct", t, r) for t, r in POSITIVE
    ]
    for i, (a, b, x, y) in enumerate(PAIRS):
        items = [
            sample(14 + i, x, a, "red", 130, 550),
            sample(8 - i, y, b, "yellow", 650, 330),
        ]
        if i % 2:
            items.reverse()
        for k, t, r in variants:
            text = t.format(a=a, b=b, x=x, y=y)
            records.append(
                {
                    "text": text,
                    "lang": "en" if text.isascii() else "zh",
                    "objects": items,
                    "arms": 2,
                    "id": f"H{len(records) + 1:03d}",
                    "kind": k,
                    "expected": place(14 + i, 8 - i, r) if r else None,
                }
            )
    assert len({r["text"] for r in records}) == 240
    freeze(ROOT / "probes/challenge.json", records)


if __name__ == "__main__":
    build()

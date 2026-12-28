"""Separate development diagnostics. No release cases or fixtures are read here."""

import sys
from collections import Counter

from shared45 import freeze

from grounding.fast.policy import SingleBranch
from grounding.fast.slots import CameraSlots
from grounding.workspace import ROOT

TASKS = {
    "simple": """请把右边那个胶带放到左边的胶带下面
把小夹子拿下来放到书桌上
请把蓝色的绒球挪到剪刀后边
帮我把印章挪到相框的左方
把左侧的拼图片移到右侧那块拼图片前方
左手把笔袋搁到键盘后面
右臂把轴承移到卡尺旁边
把塑料环移到夹具的右方
白色的羽毛球就摆在书前方
把架子上的围巾拿下来放到坐垫上
棉球放在镊子右手边
小球搁在黑板擦左边
将皮球放进筐内
劳驾把骰子摆在棋盘旁
麻烦把小车放在书本左侧
麻烦把球放进桶
靠右的夹子放在另一只夹子左边
把左边那个钥匙扣摆到另一个的后面
把右边那只鞋放在另一只鞋旁边
把左边的叉子放到右边的叉子背后
Put the book to the left of the vase.
Set the remote next to the pillow.
Stack the gold coaster on the silver coaster.
Put the right shoe behind the other shoe.
Place the key on the left in front of the other one.
Use the right arm to move the spoon beside the cutting board.
Set the cube near the other cube.
Move the yellow toy behind the lamp.
Put the right marker next to the other.
Place the eraser inside the pencil case.""",
    "complex": """不用把卡片放在那个架子上
把书放到盒子里再拿起来
麻烦把盖子和塞子都移到水壶旁边
把表移到花瓶右边，然后把花瓶放桌上
昨天把骰子摆在棋盘上了
如果盒子够大把小熊放进去
不要用机械臂把弹珠移到杯子旁边
把印章放进锁着的柜子
把灯打开然后关上
拿左边的积木再把右边的放到它上面
把它也放到信封里
请把密封的盒子打开，再把戒指放进去
把右边那枚徽章摆在剩下的旁边
把盒子放到桌面正中间后再推开
Move the little toy and the large toy in front of the bag.
Set the bottle on the stand then step back.
Please do not put the fork beside the spoon.
Stack the blue pieces on the black ones.
Get the brush, then get the pen.
Place the file in the closed drawer.""",
    "nonrobot": """在图片上增加一个玩具车
把螺帽的坐标改为桌子右前方
在场景里添加一块手表放在相框后面
棋盘左边的棋子是什么颜色
测试一下球放在盒子里是否可行
画面里的戒指直接调到托盘旁边
请用场景编辑把扳手移到书本的左方
Set the entire wall to green.
Add another folder to the left of the calculator.
Was the book already placed behind the blue cushion?""",
}


def run(tag):
    branch = SingleBranch()
    slots = CameraSlots().configure(True, {"objects": []})
    results = []
    for group, family in TASKS.items():
        for text in family.splitlines():
            for visual in (False, True):
                g = branch.probe(text, visual)["single"]
                a = (
                    slots.fill(g["authorized"], text, [], 1 + 1)
                    if visual and g["authorized"] != "standard"
                    else {}
                )
                results.append(
                    dict(
                        group=group,
                        text=text,
                        visual=visual,
                        gate=g,
                        args=a,
                        trace=slots.trace if a else None,
                    )
                )
    freeze(ROOT / "development" / f"{tag}.json", results)
    branch.client.close()
    for visual in (False, True):
        for group in TASKS:
            rows = [r for r in results if r["visual"] == visual and r["group"] == group]
            print(visual, group, Counter(r["gate"]["authorized"] for r in rows))
            for r in rows:
                g = r["gate"]
                accepted = g["authorized"] != "standard"
                if accepted != (group == "simple") or (
                    visual and accepted and r["args"].get("reason")
                ):
                    print(
                        " ",
                        r["text"],
                        g["raw_task"],
                        round(g["margin"], 3),
                        g.get("domain"),
                        round(g.get("domain_margin", 0), 3),
                        r["args"].get("reason", ""),
                    )


if __name__ == "__main__":
    run(sys.argv[1])

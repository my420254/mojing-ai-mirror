"""Unit tests for Mojing agent rule-based intent router."""

import unittest
from Mojing.agent.router import RouteLane, classify_turn_intent


class AgentRouterTest(unittest.TestCase):
    def test_chitchat_route(self) -> None:
        self.assertEqual(classify_turn_intent("在吗"), RouteLane.CHAT)
        self.assertEqual(classify_turn_intent("你好呀"), RouteLane.CHAT)
        self.assertEqual(classify_turn_intent("魔镜魔镜"), RouteLane.CHAT)
        self.assertEqual(classify_turn_intent("谢谢你！"), RouteLane.CHAT)

    def test_simple_knowledge_route(self) -> None:
        # 普通护肤问题
        self.assertEqual(classify_turn_intent("我今天脸上有点干，晚上护肤怎么安排？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("早上要涂防晒吗？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("洁面用皂基还是氨基酸？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("精华和乳液先涂哪个？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("干皮晚上能用烟酰胺吗？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("如果涂完刺痛，要不要停？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("这样护理大概几天能感觉到变化？"), RouteLane.KNOWLEDGE)
        self.assertEqual(classify_turn_intent("今晚就按这个顺序做，对吗？"), RouteLane.KNOWLEDGE)
        # “晚上护肤”绝不能因为“护肤”两个字误判为灯光
        self.assertNotEqual(classify_turn_intent("晚上护肤怎么安排"), RouteLane.ACTION)

    def test_simple_action_route(self) -> None:
        self.assertEqual(classify_turn_intent("把灯调成护肤光"), RouteLane.ACTION)
        self.assertEqual(classify_turn_intent("切换到通勤光模式"), RouteLane.ACTION)
        self.assertEqual(classify_turn_intent("太暗了，亮度调高一点"), RouteLane.ACTION)
        self.assertEqual(classify_turn_intent("声音大声一点"), RouteLane.ACTION)
        self.assertEqual(classify_turn_intent("关灯"), RouteLane.ACTION)

    def test_hard_route_system_and_media(self) -> None:
        # 带图片
        self.assertEqual(classify_turn_intent("看看我", media=["img_1.jpg"]), RouteLane.HARD)
        # 系统事件
        self.assertEqual(classify_turn_intent("[设备/系统事件] 照片已回传，快分析事实"), RouteLane.HARD)

    def test_hard_route_progress_queries(self) -> None:
        self.assertEqual(classify_turn_intent("报告好了吗？"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("日记生成了吗？"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("现在同步了吗？"), RouteLane.HARD)

    def test_hard_route_invite_photo_agreed(self) -> None:
        # 上一句邀拍，本句同意
        last_rep = "看你现在的皮肤有点泛红，你说可以我再拍一张照片分析。"
        self.assertEqual(classify_turn_intent("拍吧", last_assistant_reply=last_rep), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("好的，可以", last_assistant_reply=last_rep), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("行，先拍一下", last_assistant_reply=last_rep), RouteLane.HARD)

        # 没有邀拍上下文时的“好的”，归入普通寒暄
        self.assertEqual(classify_turn_intent("好的", last_assistant_reply=""), RouteLane.CHAT)

    def test_hard_route_tools_cabinet_and_weather(self) -> None:
        self.assertEqual(classify_turn_intent("我柜子里有什么？"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("那瓶特护霜还在不在柜子里？"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("今天广州天河天气怎么样？"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("紫外线高不高，帮我查一下"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("刚才那个产品含不含酒精？"), RouteLane.HARD)
        self.assertEqual(classify_turn_intent("帮我定个提醒，明早敷面膜"), RouteLane.HARD)


if __name__ == "__main__":
    unittest.main()

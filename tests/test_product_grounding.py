"""具体瓶名对不上来源时不放行。"""

from __future__ import annotations

import unittest

from Mojing.agent.memory.product_grounding import ProductSentenceGate, specific_product_phrases


class ProductGroundingTests(unittest.TestCase):
    def test_generic_advice_is_not_a_named_product(self) -> None:
        self.assertEqual(specific_product_phrases("可以用温和的身体乳。"), [])

    def test_named_product_must_appear_in_the_source(self) -> None:
        gate = ProductSentenceGate("我在用的珂润身体乳很好用。")
        self.assertEqual(gate.push("你说的是珂润身体乳。"), ["你说的是珂润身体乳。"])
        blocked = gate.push("也可以试试薇诺娜身体乳。")
        self.assertEqual(blocked, ["这个产品名字我没有记录。"])

    def test_tool_result_makes_the_name_allowed(self) -> None:
        gate = ProductSentenceGate("柜子里有什么？")
        gate.add_source('{"brand":"薇诺娜","product_name":"身体乳"}')
        self.assertEqual(gate.push("柜里有薇诺娜身体乳。"), ["柜里有薇诺娜身体乳。"])


if __name__ == "__main__":
    unittest.main()

from unittest import TestCase
from unittest.mock import Mock
from erp import ERP
from engine import Rule


class Available(TestCase):
    def setUp(self):
        self.e = ERP(None, lambda: None)
        self.e.option = Mock()
        self.e.search = Mock()

    def test_missing(self):
        self.e.grid = Mock(return_value=[dict(材质="吸水皮革", 颜色="标准")])
        self.assertFalse(self.e.filter_available(Rule()))
        self.e.option.assert_not_called()

    def test_partial(self):
        self.e.grid = Mock(return_value=[dict(材质="吸水皮革", 颜色="标准")])
        self.assertTrue(
            self.e.filter_available(
                Rule(materials="双面格,吸水皮革", colors="定制,标准")
            )
        )
        self.assertEqual(
            [x.args for x in self.e.option.call_args_list],
            [("材质/工艺", "吸水皮革"), ("颜色", "标准")],
        )

    def test_color(self):
        self.e.grid = Mock(return_value=[dict(材质="双面格", 颜色="定制")])
        self.assertFalse(self.e.filter_available(Rule()))
        self.assertIn("颜色", self.e.empty_reason)

    def test_error(self):
        self.e.grid = Mock(side_effect=ValueError("数据不完整"))
        with self.assertRaises(ValueError):
            self.e.filter_available(Rule())

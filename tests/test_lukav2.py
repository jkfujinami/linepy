# -*- coding: utf-8 -*-
"""Unit tests verifying backward-compatibility of LukaV2Module alias."""

import unittest
from line_bot.modules.luka import LukaModule
from line_bot.modules.lukav2 import LukaV2Module


class TestLukaV2Compatibility(unittest.TestCase):
    def test_alias_identity(self):
        """LukaV2Module が LukaModule のエイリアスとして正しく提供されていることを検証"""
        self.assertIs(LukaV2Module, LukaModule)


if __name__ == "__main__":
    unittest.main()

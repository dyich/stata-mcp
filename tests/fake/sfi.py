"""The subset of Stata's Python macro API used for graph capture."""

from pystata import config


class Macro:
    @staticmethod
    def getLocal(name):
        return ""

    @staticmethod
    def getGlobal(name):
        return config.macros.get(name, "")

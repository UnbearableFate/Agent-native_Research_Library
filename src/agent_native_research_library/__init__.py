"""Research Library release and delegated capability identity."""

PROTOCOL = 5


def __getattr__(name: str) -> str:
    # not at import: importlib.metadata takes most of the start of the native text child
    if name == "BUILD":
        from importlib.metadata import version

        return version("agent-native-research-library")
    raise AttributeError(name)

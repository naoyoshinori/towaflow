"""Write command arguments as the options text a person would type: the tests keep arguments as Python values."""

from __future__ import annotations


def quote(argument: str) -> str:
    if argument and not any(char in argument for char in " \t\r\n'\"\\"):
        return argument
    if "'" not in argument:
        return f"'{argument}'"
    return '"' + argument.replace("\\", "\\\\").replace('"', '\\"') + '"'


def argline(*arguments: str) -> str:
    """One line of options for these arguments (an argument that needs it is quoted).

    Options cannot hold a line break inside quotes, so the code after `-c` that has line breaks is passed as
    `exec('...')`, which runs the same code."""
    shown = [
        f"exec({argument!r})" if "\n" in argument and index and arguments[index - 1] == "-c" else argument
        for index, argument in enumerate(arguments)
    ]
    return " ".join(quote(argument) for argument in shown)

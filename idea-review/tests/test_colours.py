"""Checks that the browser page's stylesheet, markup and script use only the page's palette."""

import os
import re
import unittest
import urllib.parse

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "idea_review", "web")

PALETTE = {
    "#000000", "#222222", "#cccccc", "#eeeeee", "#8b0000", "#551a8b", "#3affa3", "#acfb5a",
    "#efc334", "#ff0000", "#f6df92", "#ffffff", "#f09fff", "#c350ff", "#ffbbff", "#ff00ff",
    "#00e5ee", "#63b8ff", "#00ff00", "#3aff83", "#b2baf6",
}

NAMED_COLOURS = frozenset("""
aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown
burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan
darkgoldenrod darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid
darkred darksalmon darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet
deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro
ghostwhite gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki
lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan lightgoldenrodyellow
lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen lightskyblue lightslategray
lightslategrey lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine
mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen
mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy oldlace
olive olivedrab orange orangered orchid palegoldenrod palegreen paleturquoise palevioletred
papayawhip peachpuff peru pink plum powderblue purple rebeccapurple red rosybrown royalblue
saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue slateblue slategray slategrey
snow springgreen steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow
yellowgreen
""".split())

HEX = re.compile(r"(?<![&\w])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])")
FUNCTION = re.compile(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^)]*\)", re.I)
TRANSLUCENT_BLACK = re.compile(r"rgba\(\s*0\s*,\s*0\s*,\s*0\s*,\s*0?\.\d+\s*\)", re.I)
WORD = re.compile(r"(?<![\w-])[a-zA-Z]+(?![\w(-])")
JS_STRING = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`")


def read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as handle:
        return handle.read()


def literal_colours(text):
    """Colours written as hex or as a colour function."""
    return HEX.findall(text) + FUNCTION.findall(text)


def named_colours(text):
    return [word for word in WORD.findall(text) if word.lower() in NAMED_COLOURS]


def css_values(css):
    """The value of every declaration, without quoted strings and variable names."""
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", bare)
    bare = re.sub(r"--[\w-]+", "", bare)
    return [value for block in re.findall(r"\{([^{}]*)\}", bare) for value in re.findall(r":([^;]*)", block)]


def css_colours(css):
    return literal_colours(css) + [name for value in css_values(css) for name in named_colours(value)]


def html_colours(html):
    decoded = urllib.parse.unquote(html)
    styled = re.findall(r"\b(?:fill|stroke|color|bgcolor|stop-color|content)\s*=\s*(\"[^\"]*\"|'[^']*')", decoded)
    styled += re.findall(r"\bstyle\s*=\s*\"([^\"]*)\"", decoded)
    styled += re.findall(r"<style[^>]*>(.*?)</style>", decoded, flags=re.S)
    return literal_colours(decoded) + [name for value in styled for name in named_colours(value)]


def script_colours(script):
    """Literal colours anywhere, and colour names in strings that are a colour or a style value."""
    found = literal_colours(script)
    for line in script.splitlines():
        for string in JS_STRING.findall(line):
            body = string[1:-1]
            if body.lower() in NAMED_COLOURS or ".style" in line:
                found += named_colours(body)
    return found


def outside_palette(colours):
    return [
        colour for colour in colours
        if colour.lower() not in PALETTE and not TRANSLUCENT_BLACK.fullmatch(colour)
    ]


class ColourTest(unittest.TestCase):
    def test_stylesheet_uses_only_the_palette(self):
        self.assertEqual(outside_palette(css_colours(read("style.css"))), [])

    def test_stylesheet_names_colours_only_in_its_variables(self):
        css = read("style.css")
        rules = re.sub(r":root\s*\{[^}]*\}", "", css)
        self.assertNotEqual(rules, css)
        self.assertEqual(css_colours(rules), [])

    def test_markup_uses_only_the_palette(self):
        self.assertEqual(outside_palette(html_colours(read("index.html"))), [])

    def test_script_uses_only_the_palette(self):
        self.assertEqual(outside_palette(script_colours(read("app.js"))), [])


if __name__ == "__main__":
    unittest.main()

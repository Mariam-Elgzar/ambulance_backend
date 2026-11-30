import arabic_reshaper
from bidi.algorithm import get_display


def ar(text: str) -> str:
    """
    Prepare Arabic text for rendering in PDF:
    - Reshape letters (connect them properly)
    - Apply bidi algorithm (right-to-left order)
    """
    if not text:
        return ""
    reshaped = arabic_reshaper.reshape(str(text))
    return get_display(reshaped)
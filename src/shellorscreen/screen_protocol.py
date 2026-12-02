"""Screenshot pixels are the model's GUI coordinates; map once at execution."""
from __future__ import annotations

import base64
import copy
import io
from dataclasses import asdict, dataclass

VERSION = "screenshot-pixels-v1"
COORDINATES = (
    "GUI coordinates are pixels in the most recent desktop screenshot, whose width and height "
    "are stated with the image. The origin (0, 0) is its top-left corner; x increases rightward "
    "and y downward. Use this same coordinate system for clicks, double-clicks, drag endpoints, "
    "and scroll anchors. The runner maps screenshot pixels to desktop pixels."
)


@dataclass(frozen=True)
class ScreenGeometry:
    desktop_width: int
    desktop_height: int
    image_width: int
    image_height: int
    detail: str

    def metadata(self):
        return {"version": VERSION, **asdict(self)}

    def description(self):
        return (f"Desktop screenshot: {self.image_width} x {self.image_height} pixels. "
                f"GUI x ranges from 0 to {self.image_width - 1}; "
                f"GUI y ranges from 0 to {self.image_height - 1}.")

    def desktop_action(self, action):
        if action.get("action") != "gui":
            return action
        result = copy.deepcopy(action)
        actions = result.get("arguments", {}).get("actions")
        if not isinstance(actions, list):
            return result  # The existing action validator reports malformed tool arguments.
        for item in actions:
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                continue
            pairs = (("x1", "y1"), ("x2", "y2")) if item.get("type") == "drag" else (
                (("x", "y"),) if item.get("type") in {"click", "double_click", "scroll"} else ())
            for x, y in pairs:
                for key, factor in ((x, self.desktop_width / self.image_width),
                                    (y, self.desktop_height / self.image_height)):
                    value = item.get(key)
                    if factor != 1 and isinstance(value, (int, float)) and not isinstance(value, bool):
                        item[key] = round(value * factor)
        return result


def prepare_screen(data: bytes, model: str):
    """Explicitly size legacy GPT-5 inputs; preserve native pixels for newer models."""
    from PIL import Image
    model = model.removeprefix("openai/")
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        size = (width, height)
        if model == "gpt-5" or model.startswith(("gpt-5-2025-", "gpt-5-mini")):
            scale = min(1., 2048 / max(size), 768 / min(size))
            size = (int(width * scale), int(height * scale))
            detail = "high"
        elif model.startswith(("gpt-5.4", "gpt-5.6", "gpt-6")):
            detail = "original"
        else:
            detail = "high"
        if size != image.size:
            out = io.BytesIO()
            image.resize(size, Image.Resampling.LANCZOS).save(out, format="PNG")
            data = out.getvalue()
    geometry = ScreenGeometry(width, height, *size, detail)
    block = {"type": "image_url", "image_url": {
        "url": "data:image/png;base64," + base64.b64encode(data).decode(), "detail": detail}}
    return block, geometry

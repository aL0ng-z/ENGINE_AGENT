"""燃烧室结果图片请求的纯解析。"""

from __future__ import annotations
import re


def combustion_field_image_request(text: str) -> dict[str, str] | None:
    normalized = str(text or "").strip().casefold()
    if not normalized or not re.search(
        r"看看|查看|看一下|看下|展示|显示|打开|给我|云图|等值图|分布图|"
        r"show|display|open|contour|plot",
        normalized,
        re.IGNORECASE,
    ):
        return None
    if re.search(
        r"出口.{0,12}(?:流场|场分布|云图)|(?:流场|场分布|云图).{0,12}出口|"
        r"outlet.{0,20}(?:flow field|field|contour)",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "outlet_surface_fields",
            "artifact_name": "surface_fields.png",
            "label": "燃烧室出口表面流场（静温、表压、速度模和混合分数）",
        }
    if re.search(
        r"出口.{0,12}(?:静温|温度(?:场)?|表压|静压|速度模|速度大小|混合分数)|"
        r"(?:静温|温度(?:场)?|表压|静压|速度模|速度大小|混合分数).{0,12}出口|"
        r"outlet.{0,20}(?:static temperature|pressure|velocity|mixture fraction)",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "outlet_surface_fields",
            "artifact_name": "surface_fields.png",
            "label": "燃烧室出口表面流场（静温、表压、速度模和混合分数）",
        }
    if re.search(
        r"(?:mid|纵向|中间|中心).{0,12}(?:截面|切面)?.{0,12}总温|"
        r"总温.{0,12}(?:mid|纵向|中间|中心|截面|切面)|"
        r"mid.{0,20}total temperature",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "mid_total_temperature",
            "artifact_name": "mid_total_temperature.png",
            "label": "燃烧室纵向 mid 截面总温云图",
        }
    if re.search(r"残差|收敛曲线|residual", normalized, re.IGNORECASE):
        return {
            "key": "residuals",
            "artifact_name": "residuals.png",
            "label": "燃烧室 Fluent 残差历史",
        }
    if re.search(
        r"性能历史|性能曲线|燃烧效率.{0,8}(?:历史|变化|曲线)|performance history",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "performance_history",
            "artifact_name": "performance_history.png",
            "label": "燃烧室 Fluent 性能历史",
        }
    return None

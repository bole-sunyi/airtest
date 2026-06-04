from __future__ import annotations

"""
把点击后截图落到 Excel 模板里的工具模块。

这个文件专门解决两件事：
1. 按点击顺序把截图名称写进 A 列；
2. 把对应截图按比例缩放后插入 B 列。

这样业务同学打开模板时，不需要理解 Airtest 日志结构，
只看 Excel 就能按顺序核对每一步点击后的页面状态。
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict, cast

if TYPE_CHECKING:
    from openpyxl.worksheet.worksheet import Worksheet

from .screenshot_utils import build_resized_png_buffer


class ClickSnapshotRecord(TypedDict, total=False):
    image_name: str
    image_path: str


class _AnchorMarkerLike(Protocol):
    row: int
    col: int

# 这些常量统一管理模板位置、工作表名和图片尺寸。
# 以后如果模板地址或缩略图大小要调整，优先改这里即可。
DEFAULT_EXCEL_TEMPLATE_PATH = Path("/Users/sunyi/Downloads/多语测试模板.xlsx")
DEFAULT_SHEET_NAME = "Sheet1"
DEFAULT_START_ROW = 3
NAME_COLUMN = "A"
IMAGE_COLUMN = "B"
MAX_IMAGE_WIDTH_PX = 640
MAX_IMAGE_HEIGHT_PX = 360
MIN_NAME_COLUMN_WIDTH = 24
MIN_IMAGE_COLUMN_WIDTH = 55


def export_click_screenshots_to_excel(
    click_snapshot_records: Sequence[ClickSnapshotRecord | Mapping[str, object]],
    workbook_path: Path = DEFAULT_EXCEL_TEMPLATE_PATH,
    sheet_name: str = DEFAULT_SHEET_NAME,
    start_row: int = DEFAULT_START_ROW,
) -> Path:
    """
    把点击后的截图按顺序写入 Excel。

    约定：
    1. 从 A 列写截图文件名；
    2. 从 B 列插入对应截图；
    3. 默认从第 3 行开始，保留模板已有表头。
    """
    workbook_path = workbook_path.expanduser().resolve()
    if not workbook_path.exists():
        raise FileNotFoundError(f"找不到 Excel 模板文件: {workbook_path}")

    from openpyxl import load_workbook

    # 允许模板里自定义 sheet 名。
    # 如果指定 sheet 不存在，就退回当前活动 sheet，降低模板误配置时的使用门槛。
    workbook = load_workbook(workbook_path)
    worksheet = cast(
        "Worksheet",
        workbook[sheet_name] if sheet_name in workbook.sheetnames else workbook.active,
    )

    # 先清空旧内容，再写本轮结果，避免多次执行后旧图和新图叠在一起。
    _clear_output_area(worksheet, start_row=start_row)
    max_name_width = MIN_NAME_COLUMN_WIDTH
    max_image_width = MIN_IMAGE_COLUMN_WIDTH

    for offset, record in enumerate(click_snapshot_records):
        row = start_row + offset
        image_name = _read_record_text(record, "image_name")
        image_path = Path(_read_record_text(record, "image_path")).expanduser().resolve()
        # 某条记录如果名称为空，或者图片文件已经不存在，就跳过。
        # 这样整批导出不会因为一张异常图片而全部失败。
        if not image_name or not image_path.exists():
            continue

        worksheet[f"{NAME_COLUMN}{row}"] = image_name
        inserted_width, row_height = _insert_image(worksheet, f"{IMAGE_COLUMN}{row}", image_path)
        worksheet.row_dimensions[row].height = row_height
        max_name_width = max(max_name_width, min(len(image_name) * 1.2, 60))
        max_image_width = max(max_image_width, _pixels_to_excel_width(inserted_width))

    worksheet.column_dimensions[NAME_COLUMN].width = max_name_width
    worksheet.column_dimensions[IMAGE_COLUMN].width = max_image_width

    workbook.save(workbook_path)
    return workbook_path


def _clear_output_area(worksheet: "Worksheet", start_row: int) -> None:
    """清空输出区域中的旧文件名、旧图片和旧行高。"""
    max_row = max(worksheet.max_row, start_row)
    for row in range(start_row, max_row + 1):
        worksheet[f"{NAME_COLUMN}{row}"] = None
        worksheet[f"{IMAGE_COLUMN}{row}"] = None
        worksheet.row_dimensions[row].height = None

    remained_images: list[object] = []
    for image in _get_worksheet_images(worksheet):
        anchor = cast(object | None, getattr(image, "anchor", None))
        marker = cast(_AnchorMarkerLike | None, getattr(anchor, "_from", None))
        if marker is None:
            remained_images.append(image)
            continue
        row_index = int(marker.row) + 1
        col_index = int(marker.col) + 1
        # A/B 列、起始行之后的图片都属于本工具的输出区域，重新导出时要移除。
        if row_index >= start_row and col_index in (1, 2):
            continue
        remained_images.append(image)
    setattr(worksheet, "_images", remained_images)


def _insert_image(worksheet: "Worksheet", cell: str, image_path: Path) -> tuple[int, float]:
    """
    把图片按比例缩放后插入指定单元格。

    返回值是 `(缩放后宽度像素, 建议行高 points)`。
    """
    from openpyxl.drawing.image import Image as OpenpyxlImage

    buffer, width, height = build_resized_png_buffer(
        image_path,
        max_width_px=MAX_IMAGE_WIDTH_PX,
        max_height_px=MAX_IMAGE_HEIGHT_PX,
        prefer_landscape=True,
    )
    excel_image = OpenpyxlImage(buffer)
    excel_image.width = width
    excel_image.height = height
    worksheet.add_image(excel_image, cell)

    # openpyxl 行高单位是 point，近似按 0.75 换算像素。
    return width, max(height * 0.75, 20)


def _get_worksheet_images(worksheet: "Worksheet") -> list[object]:
    """安全读取 worksheet 当前挂载的图片列表。"""
    images = cast(object, getattr(worksheet, "_images", []))
    return list(cast(list[object], images)) if isinstance(images, list) else list(cast(list[object], images or []))


def _read_record_text(record: ClickSnapshotRecord | Mapping[str, object], key: str) -> str:
    """把截图记录里的值安全转成字符串，避免类型检查器把动态字段标红。"""
    value = record.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def _pixels_to_excel_width(width_px: int) -> float:
    """
    把像素宽度近似换算成 Excel 列宽单位。

    这里采用经验公式，目标不是像素级精确，而是让横版图能完整显示在单元格里。
    """
    return max(round((max(width_px, 12) + 5) / 7, 2), MIN_IMAGE_COLUMN_WIDTH)

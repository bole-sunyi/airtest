from __future__ import annotations
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportAny=false, reportExplicitAny=false, reportUnusedCallResult=false

"""
Poco 业务执行辅助模块。

这里封装了“怎么找控件、怎么点击、怎么截图、怎么导出节点树”这些通用能力，
让单模块脚本只需要关心自己的 YAML 步骤，而不用重复写底层 Poco 细节。

可以把它理解成：
单模块脚本负责“说要做什么”，这个文件负责“把动作真正执行出来”。
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from airtest.core.api import sleep, snapshot, touch
from airtest.core.helper import log as airtest_log
from poco.drivers.android.uiautomation import AndroidUiautomationPoco

from .screenshot_utils import normalize_image_file_for_landscape


def build_android_poco() -> AndroidUiautomationPoco:
    """
    【初始化函数】创建一个 Android Poco 驱动实例。
    驱动就像是我们的“眼睛”和“手”，用来查看手机屏幕上的控件并进行操作。
    """
    # 从环境变量读取配置，决定是否使用 Airtest 的输入系统（通常建议开启，兼容性更好）
    use_airtest_input = env_flag("POCO_USE_AIRTEST_INPUT", default=True)
    # 决定是否在每一步操作后都自动截一张图（测试排障很有用，但会运行慢一点）
    screenshot_each_action = env_flag("POCO_SCREENSHOT_EACH_ACTION", default=False)
    
    return AndroidUiautomationPoco(
        use_airtest_input=use_airtest_input,
        screenshot_each_action=screenshot_each_action,
    )


def env_flag(name: str, default: bool = False) -> bool:
    """
    【辅助工具】读取环境变量并转换为 True/False。
    比如环境变量设置了 POCO_USE_AIRTEST_INPUT=1，这里就会返回 True。
    """
    # 先把环境变量原始字符串拿出来。
    raw_value = os.environ.get(name, "")
    if not raw_value:
        # 如果完全没传这个环境变量，就使用函数调用时给的默认值。
        return default
    # 这里统一兼容几种常见“表示真”的写法。
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def dump_visible_nodes(
    poco: AndroidUiautomationPoco,
    output_path: Path,
    max_depth: int = 15,
) -> list[dict[str, Any]]:
    """
    【数据采集函数】采集当前屏幕上所有的控件信息（控件树）。
    这就像是给屏幕拍一个“X光片”，把每一个按钮、文字的位置和属性都记录下来。
    
    参数:
        poco: 已经初始化好的驱动
        output_path: 采集结果保存的文件路径（通常是 poco_nodes.json）
        max_depth: 采集的深度。深度越大，抓到的细节越多（比如嵌套很深的按钮）
    """
    # 让 Poco 吐出原始的层级数据
    root = poco.agent.hierarchy.dump()
    flattened: list[dict[str, Any]] = []

    def walk(node: dict[str, Any], depth: int, path: str) -> None:
        """
        【内部递归工具】顺着控件树往下走，把每一个节点都“拉平”存到列表里。
        """
        if depth > max_depth:
            return

        # Poco 的属性有时在 payload 字段里，有时在外面，我们要兼容处理
        payload_data = node.get("payload", {})
        
        # 提取小白也能看懂的核心属性
        payload = {
            "path": path,                                 # 节点在树里的路径
            "name": payload_data.get("name", node.get("name", "")), # 节点的内部名称
            "type": payload_data.get("type", node.get("type", "")), # 控件类型（如 TextView, Button）
            "text": payload_data.get("text", node.get("text", "")), # 按钮上显示的文字
            "resourceId": payload_data.get("resourceId", node.get("resourceId", "")), # 程序员给按钮起的 ID
            "package": payload_data.get("package", ""),   # 属于哪个 App
            "visible": payload_data.get("visible", True), # 屏幕上是否看得见
            "clickable": payload_data.get("clickable", False) or payload_data.get("touchable", False), # 是否可以点击
            "enabled": payload_data.get("enabled", True), # 是否启用（没禁用的按钮才能点）
            "focusable": payload_data.get("focusable", False),
            "desc": payload_data.get("description", payload_data.get("desc", node.get("desc", ""))), # 隐藏的描述文字
            "pos": payload_data.get("pos", node.get("pos", [])), # 在屏幕上的坐标 [x, y] (范围 0-1)
            "size": payload_data.get("size", node.get("size", [])), # 按钮的大小 [宽, 高]
            "anchorPoint": payload_data.get("anchorPoint", node.get("anchorPoint", [])), # 锚点位置
        }

        # 过滤噪音：只有看得见、或者有名字/文字的节点才值得我们记录
        if payload["visible"] or payload["name"] or payload["text"]:
            flattened.append(payload)

        # 继续找这个节点的“孩子”们（下一层控件）
        children = node.get("children", []) or []
        for index, child in enumerate(children):
            # 给孩子起个带编号的路径，方便我们排查
            child_name = child.get("name", child.get("payload", {}).get("name", "node"))
            walk(child, depth + 1, f"{path}/{index}:{child_name}")

    # 从根节点开始“散步”采集
    walk(root, 0, "root")
    
    # 创建文件夹并把采集结果写成 JSON 文件
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(flattened, ensure_ascii=False, indent=2), encoding="utf-8")
    return flattened


def execute_steps(
    poco: AndroidUiautomationPoco,
    steps: list[dict[str, Any]],
    snapshot_dir: Path,
) -> list[dict[str, Any]]:
    """
    【业务流执行函数】按照配置文件里的步骤，一个一个去执行。
    这是整个脚本的“指挥部”。
    
    参数:
        poco: Poco 驱动实例
        steps: 从 YAML 加载的步骤列表
        snapshot_dir: 截图存放的独立文件夹（例如 stamp_screen）。
                      遵循“一模块一文件夹”规则，让日志目录保持整洁。
    """
    # 确保截图文件夹存在，如果不存在就创建一个
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    total_steps = len(steps)
    click_snapshot_records: list[dict[str, Any]] = []
    click_order = 0
    
    # 循环遍历配置文件里的每一个 step
    for index, step in enumerate(steps, start=1):
        action = step["action"]      # 动作：click, wait, snapshot, sleep 等
        name = step.get("name", f"step_{index}") # 这一步叫什么名字
        selector = step.get("selector", {})      # 怎么找到目标控件
        _record_step_context(index=index, total_steps=total_steps, action=action, name=name)
        
        # 如果配置了 selector，就尝试在屏幕上定位这个控件
        target = resolve_target(poco, selector) if selector else None

        # --- 逻辑分支判断：根据 action 决定做什么 ---
        
        if action == "wait":
            # 等待某个控件出现
            timeout = float(step.get("timeout", 15))
            if not target:
                raise ValueError(f"{name}: wait 动作缺少 selector (我不知道在等谁)")
            # 只要控件在超时时间内出现，就说明这一关通过。
            target.wait_for_appearance(timeout=timeout)
            
        elif action == "click":
            # 点击操作
            click_order += 1
            if target and target.exists():
                # 情况 1: 找到了控件，直接点它
                timeout = float(step.get("timeout", 15))
                target.wait_for_appearance(timeout=timeout)
                target.click()
            elif "fallback_pos" in step:
                # 情况 2: 没找到控件（可能是游戏贴图），但配置了备用坐标
                x, y = step["fallback_pos"]
                # 使用 Airtest 的 touch 命令点击百分比坐标 [0-1]
                touch((x, y))
            else:
                # 既没控件又没坐标，报错提示
                raise ValueError(f"{name}: click 动作既没找到控件，也没有配置 fallback_pos 坐标")
                
        elif action == "snapshot":
            # 主动执行一张截图。
            # 如果 YAML 里没写 filename，就自动用步骤 name 作为文件名。
            filename = _build_ordered_snapshot_filename(
                index=index,
                raw_filename=step.get("filename", f"{name}.png"),
            )
            _capture_landscape_snapshot(
                image_path=snapshot_dir / filename,
                message=step.get("message", name),
            )
            
        elif action == "sleep":
            # 强制等待几秒。
            # 这类步骤通常用于等动画、等网络、等页面稳定。
            sleep(float(step.get("seconds", 1)))
            
        elif action == "assert_exists":
            # 断言（检查）某个控件是否存在
            timeout = float(step.get("timeout", 15))
            if not target:
                raise ValueError(f"{name}: assert_exists 动作缺少 selector")
            target.wait_for_appearance(timeout=timeout)
            
        else:
            raise ValueError(f"不支持的业务动作: {action} (请检查 yaml 拼写是否正确)")

        # 操作后如果配置了 snapshot_after，就再截一张图记录状态
        if step.get("snapshot_after", False):
            snapshot_delay_seconds = _get_snapshot_delay_seconds(step, action)
            if snapshot_delay_seconds > 0:
                # 点击后立刻截图经常会拿到动画中间态，这里先等界面稳定一下。
                sleep(snapshot_delay_seconds)
            # snapshot_after 属于“动作执行完后自动补一张图”。
            # 现在默认也走 name.png 规则，方便小白直接从文件名看出每张图的用途。
            snapshot_name = _build_ordered_snapshot_filename(
                index=index,
                raw_filename=step.get("snapshot_name", f"{name}.png"),
            )
            _capture_landscape_snapshot(
                image_path=snapshot_dir / snapshot_name,
                message=step.get("snapshot_message", name),
            )
            if action == "click":
                click_snapshot_records.append(
                    {
                        "click_order": click_order,
                        "step_index": index,
                        "step_name": name,
                        "image_name": snapshot_name,
                        "image_path": str((snapshot_dir / snapshot_name).resolve()),
                    }
                )

    return click_snapshot_records


def _build_ordered_snapshot_filename(index: int, raw_filename: str) -> str:
    """
    为截图文件名补一个固定宽度的步骤序号前缀。

    这样无论是在日志目录里按文件名看，还是在某些按文件名展示的面板里看，
    截图顺序都会稳定对齐到实际执行顺序。
    """
    path = Path(raw_filename)
    prefix = f"{index:02d}_"
    if re.match(r"^\d{2}_", path.name):
        return path.name
    return f"{prefix}{path.name}"


def _capture_landscape_snapshot(image_path: Path, message: str) -> None:
    """
    保存业务截图，并在落盘后统一修正成横版。

    当前项目的业务页面是横屏为主，所以这里把竖版截图统一旋转成横版，
    避免日志目录和 Excel 模板里看到的图片方向不一致。
    """
    _ = snapshot(filename=str(image_path), msg=message)
    _ = normalize_image_file_for_landscape(image_path)


def _get_snapshot_delay_seconds(step: dict[str, Any], action: str) -> float:
    """
    计算 `snapshot_after` 前需要等待多久。

    规则：
    1. 优先使用显式配置的 `snapshot_delay_seconds`；
    2. 兼容沿用现有 YAML 里的 `sleep_after`；
    3. 对 click 动作，如果都没配，默认等待 1 秒再截图。
    """
    if "snapshot_delay_seconds" in step:
        return float(step.get("snapshot_delay_seconds", 0) or 0)
    if "sleep_after" in step:
        return float(step.get("sleep_after", 0) or 0)
    if action == "click":
        return 1.0
    return 0.0


def _record_step_context(index: int, total_steps: int, action: str, name: str) -> None:
    """
    在 Airtest 的原始 log.txt 里插入一条“业务步骤上下文”。

    后续日志清洗阶段会利用这条上下文，把 step 名称补到 touch/snapshot/sleep 等动作上，
    让最终日志更适合人工直接阅读。
    """
    airtest_log(
        json.dumps(
            {
                "kind": "step_context",
                "step_index": index,
                "step_total": total_steps,
                "step_action": action,
                "step_name": name,
            },
            ensure_ascii=False,
        ),
        desc="STEP_CONTEXT",
        snapshot=False,
    )


def resolve_target(
    poco: AndroidUiautomationPoco,
    selector: dict[str, Any],
):
    """
    【定位工具】把配置文件里的 selector 翻译成 Poco 驱动能懂的查询语句。
    支持按 text, resourceId, type 等各种属性找人。
    """
    attrs: dict[str, Any] = {}
    name = str(selector.get("name") or "") # 控件的名字（对应 Poco 的第一个参数）

    # 把我们熟悉的属性名映射到 Poco 的内部参数
    if selector.get("text"):
        attrs["text"] = selector["text"]
    if selector.get("text_matches"):
        attrs["textMatches"] = selector["text_matches"]
    if selector.get("type"):
        attrs["type"] = selector["type"]
    if selector.get("resourceId"):
        attrs["resourceId"] = selector["resourceId"]
    if selector.get("resource_id"):
        attrs["resourceId"] = selector["resource_id"]
    if selector.get("desc"):
        attrs["desc"] = selector["desc"]
    if selector.get("name_matches"):
        attrs["nameMatches"] = selector["name_matches"]

    # 构造 Poco 查询对象
    # 这里先按“当前节点条件”查一次。
    target = poco(name, **attrs)

    # 如果配置了 parent，说明这个控件在某个特定的父节点下面
    parent = selector.get("parent")
    if parent:
        # 先找到爸爸，再在爸爸的“后代”(offspring) 里找这个控件
        parent_target = resolve_target(poco, parent)
        target = parent_target.offspring(name, **attrs)

    return target


def load_steps(flow_path: Path) -> dict[str, Any]:
    """
    【配置加载器】把 YAML 文件读进内存，变成 Python 字典。
    """
    import yaml
    # safe_load 比较安全，适合读这种“纯配置型 YAML”。
    # 如果文件里什么都没有，就返回空字典，避免后面直接报 NoneType 错误。
    return yaml.safe_load(flow_path.read_text(encoding="utf-8")) or {}

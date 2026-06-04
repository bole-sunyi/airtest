# -*- coding: utf-8 -*-
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------
# 【模块说明】
# 这个脚本专门负责执行 atw_test 模块。
# 它会：
# 1. 读取 config/atw_test.yaml 里的步骤配置；
# 2. 启动目标 App；
# 3. 按照配置一步一步点击；
# 4. 把截图和 Poco 节点清单保存到本次运行的日志目录里。
# ---------------------------------------------------------------

# 先反推出项目根目录。
# 当前文件在 cases/atw_test.air/atw_test.py，
# 因此往上退 2 层就是项目根目录 airtest_test。
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 把 src 目录加入 Python 搜索路径。
# 这样无论你是从项目根目录运行，还是在别的目录直接点运行这个脚本，
# Python 都能找到 airtest_ai_runner 这个我们自己写的工具包。
sys.path.insert(0, str(PROJECT_ROOT / "src"))

# 尝试导入 airtest 核心 API，兼容某些 IDE 没把用户 site-packages 自动加进路径的场景。
try:
    from airtest.core.api import auto_setup, home, sleep, start_app, stop_app
except ImportError:
    # 如果导入失败，尝试将 airtest 所在路径添加到系统路径后重新导入。
    import site

    user_site = site.getusersitepackages()
    if user_site not in sys.path:
        sys.path.insert(0, user_site)
    from airtest.core.api import auto_setup, home, sleep, start_app, stop_app

# ST.LOG_DIR 是 Airtest 在本次运行中分配给我们的日志目录。
# ST.SAVE_IMAGE 用来控制 Airtest 是否额外生成一批时间戳日志截图。
# 后面所有截图、节点清单都要放到这里，避免文件乱丢。
from airtest.core.settings import Settings as ST

from airtest_ai_runner.device_utils import build_android_device_uri, resolve_airtest_devices
from airtest_ai_runner.excel_export import export_click_screenshots_to_excel
from airtest_ai_runner.poco_utils import build_android_poco, dump_visible_nodes, execute_steps, load_steps
from airtest_ai_runner.log_utils import sanitize_airtest_log
from airtest_ai_runner.paths import clear_artifacts_root, get_module_log_dir
from airtest_ai_runner.single_run_report import write_single_case_reports

# 模块名称统一集中写在这里，后面打印日志和生成截图目录时都会用到。
MODULE_NAME = "atw_test"
# 后面 auto_setup 和报告里都会复用，避免同一份配置写很多遍。
ADB_HOST = "127.0.0.1"
ADB_PORT = 5037
DEVICE_SERIAL = os.environ.get("DEVICE_SERIAL", "127.0.0.1:16448").strip()
DEVICE_URI = build_android_device_uri(ADB_HOST, ADB_PORT, DEVICE_SERIAL)

# 从环境变量读取包名。
# 如果用户没有手动传入，就默认使用项目当前在跑的游戏包名。
PACKAGE_NAME = os.environ.get("APP_PACKAGE_NAME", "slots.pcg.casino.games.free.android").strip()

# 指向本模块自己的业务流配置文件。
# 这里使用“绝对路径”拼接方式，避免因为运行目录不同而找不到 YAML。
FLOW_CONFIG_PATH = PROJECT_ROOT / "config" / "atw_test.yaml"


def main():
    """
    【主程序入口】
    新手可以把它理解成“总控制台”：
    所有准备动作、启动动作、点击动作、收尾动作，都是从这里按顺序执行的。
    """
    started_at = datetime.now().isoformat(timespec="seconds")
    log_dir = get_module_log_dir(MODULE_NAME)
    log_dir.mkdir(parents=True, exist_ok=True)
    status = "failed"
    return_code = 1
    error_text = ""

    try:
        print(f"--- 开始执行模块: {MODULE_NAME} ---")

        # 第 1 步：先清空下载目录里的旧产物。
        # 这样每次手动执行单模块脚本时，/Users/sunyi/Downloads/artifacts 里只保留本次最新结果。
        artifacts_root = clear_artifacts_root()
        print(f"已清空旧产物目录: {artifacts_root}")
        log_dir = get_module_log_dir(MODULE_NAME)
        log_dir.mkdir(parents=True, exist_ok=True)

        # 第 2 步：初始化 Airtest。
        # 放在 main() 里执行，而不是文件导入时就执行，
        # 这样如果连接失败，我们也有机会补生成报告文件。
        auto_setup(
            __file__,
            devices=resolve_airtest_devices(DEVICE_URI),
            logdir=str(log_dir),
        )
        # 关闭 Airtest 自动落地的时间戳日志截图，只保留我们自己明确保存的业务截图。
        # 这样 log_dir 根目录里就不会再混入一批不需要的 .jpg 过程图。
        setattr(ST, "SAVE_IMAGE", False)

        # 第 3 步：先确认配置文件真的存在。
        # 如果文件不存在，后面的流程就没有“脚本说明书”可读，必须立刻报错停止。
        if not FLOW_CONFIG_PATH.exists():
            raise FileNotFoundError(f"【找不到配置文件】请先检查是否存在: {FLOW_CONFIG_PATH.resolve()}")

        # 第 4 步：把 YAML 文件读取进来。
        # flow 就像一本字典，里面保存了启动等待时间、是否导出 Poco 树、具体步骤列表等信息。
        flow = load_steps(FLOW_CONFIG_PATH)
        steps = flow.get("steps", [])
        startup_wait_seconds = float(flow.get("startup_wait_seconds", 20))
        stop_app_after_run = bool(flow.get("stop_app_after_run", False))
        dump_poco_tree = bool(flow.get("dump_poco_tree", True))

        # 如果步骤列表是空的，继续执行没有意义，所以这里给出明确提示。
        if not steps:
            raise ValueError(f"【配置为空】{FLOW_CONFIG_PATH.resolve()} 里没有 steps，脚本不知道该点哪里。")

        # 第 5 步：准备日志目录。
        # 如果 auto_setup 成功拿到了更准确的日志目录，这里用最新的 ST.LOG_DIR 覆盖掉前面的兜底路径。
        log_dir = Path(ST.LOG_DIR or get_module_log_dir(MODULE_NAME))
        log_dir.mkdir(parents=True, exist_ok=True)

        # 第 6 步：回到桌面并启动 App。
        # 这样做是为了尽量把每次运行都拉回到相同起点，减少偶发问题。
        print("正在回到手机桌面并重新启动 App...")
        home()
        start_app(PACKAGE_NAME)
        print(f"App 已启动，先等待 {startup_wait_seconds} 秒，让游戏把资源和页面加载完整。")
        sleep(startup_wait_seconds)

        # 第 7 步：初始化 Poco。
        # Poco 就像脚本的“眼睛”和“手”，后面所有找控件、点控件的操作都依赖它。
        print("正在初始化 Poco 控件引擎...")
        poco = build_android_poco()

        # 第 8 步：按“模块独立截图目录”规则，专门创建 atw_screen 文件夹。
        # 这样 atw 模块的截图永远单独存放，不会和别的模块混在一起。
        snapshot_dir = log_dir / "atw_screen"
        snapshot_dir.mkdir(parents=True, exist_ok=True)

        # 第 9 步：如果配置里要求导出 Poco 节点树，就把当前页面结构保存下来。
        # 这个文件对排查“为什么点不到按钮”特别有帮助。
        if dump_poco_tree:
            poco_nodes_file = log_dir / "poco_nodes.json"
            print(f"正在导出当前页面 Poco 节点树: {poco_nodes_file}")
            dump_visible_nodes(poco, poco_nodes_file)

        # 第 10 步：执行 YAML 里定义的所有步骤。
        # execute_steps 会自动识别每一步是点击、等待、截图还是断言。
        print(f"即将开始执行业务流，共 {len(steps)} 个步骤。")
        click_snapshot_records = execute_steps(
            poco=poco,
            steps=steps,
            snapshot_dir=snapshot_dir,
        )

        # 第 11 步：把点击后截图同步写入多语测试模板。
        # 这里固定保留模板表头，从 A3/B3 开始按点击顺序写入名称和图片。
        excel_output = export_click_screenshots_to_excel(click_snapshot_records)
        print(f"多语测试模板已更新: {excel_output}")

        # 第 12 步：根据配置决定是否关闭 App。
        # 有些时候测试结束后想保留现场做人工检查，所以这里不强制关闭。
        if stop_app_after_run:
            stop_app(PACKAGE_NAME)
            print("模块执行完成，已按配置自动关闭 App。")
        else:
            print("模块执行完成，按配置保留 App 当前界面，方便手动检查。")

        # 第 13 步：把关键输出位置打印出来，方便新手第一时间找到证据文件。
        print(f"截图目录: {snapshot_dir.resolve()}")
        print(f"日志目录: {log_dir.resolve()}")
        print(f"--- 模块执行结束: {MODULE_NAME} ---")
        status = "passed"
        return_code = 0
    except Exception:
        error_text = traceback.format_exc()
        raise
    finally:
        finished_at = datetime.now().isoformat(timespec="seconds")
        # 在收口阶段把 Airtest 原始 log.txt 清洗一遍。
        # 这样用户最终看到的日志会更聚焦“点了什么、截了什么业务图”，
        # 不会再被 try_log_screen 这种内部截图动作刷屏。
        sanitize_airtest_log(log_dir / "log.txt")
        report_json, report_md, report_html = write_single_case_reports(
            module_name=MODULE_NAME,
            device_name=DEVICE_SERIAL,
            log_dir=log_dir,
            status=status,
            return_code=return_code,
            started_at=started_at,
            finished_at=finished_at,
            error_text=error_text,
        )
        print(f"模块报告 JSON: {report_json.resolve()}")
        print(f"模块报告 Markdown: {report_md.resolve()}")
        print(f"模块报告 HTML: {report_html.resolve()}")


if __name__ == "__main__":
    main()

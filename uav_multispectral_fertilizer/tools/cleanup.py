"""项目精简清理脚本。
用途: 删除与网页后端无关的GUI、演示、旧入口、冗余 Markdown 文档等。
默认采取 dry-run（仅打印），真正执行需加 --apply 或设置环境变量 CLEAN_APPLY=1。
保留清单(默认):
  - web_app.py, prescription_service.py, processing.py, file_utils.py, config.py, log_utils.py
  - resources/ 目录 (输入输出)
  - models/ 模型目录
  - requirements.txt
  - web_templates/, static/
  - progress_manager.py
  - cleanup.py (自身)
可选保留 tests: 使用 --keep-tests 保留 test/ 目录。
使用示例:
  python cleanup.py            # 仅预览
  python cleanup.py --apply    # 执行删除
  python cleanup.py --apply --keep-tests
"""
from __future__ import annotations
import os, argparse, shutil
from pathlib import Path

KEEP_FILES = {
    'web_app.py', 'prescription_service.py', 'processing.py', 'file_utils.py',
    'config.py', 'log_utils.py', 'requirements.txt', 'progress_manager.py',
    'cleanup.py', 'README_WEB_MIN.md'
}
KEEP_DIRS = {
    'resources', 'models', 'web_templates', 'static'
}
# 说明：本项目当前使用 /static 挂载静态资源目录；历史上的 web_static 目录已不再需要。

# 新增: 保留精简 README
MARKDOWN_ALLOWLIST = {'README_WEB.md', 'README_WEB_MIN.md'}  # 保留的 md

EXTRA_REMOVE_PATTERNS = [
    'gui.py', 'cluster_demo.py', 'main.py', 'main_v0.py', 'convert.py',
    'cli_utils.py', 'diagnose_outputs.py', 'visualization.py'
]
EXTRA_REMOVE_DIRS = [
    '__pycache__', 'test', 'test_models', 'tmp_upload_list.txt'
]

def should_keep(path: Path, keep_tests: bool) -> bool:
    name = path.name
    if path.is_dir():
        if name in KEEP_DIRS:
            return True
        if keep_tests and name == 'test':
            return True
        return False
    # 文件
    if name in KEEP_FILES:
        return True
    if name.endswith('.md'):
        return name in MARKDOWN_ALLOWLIST
    return False

def collect_targets(root: Path, keep_tests: bool):
    remove_files = []
    remove_dirs = []
    for item in root.iterdir():
        if item.is_dir():
            if not should_keep(item, keep_tests):
                if item.name in EXTRA_REMOVE_DIRS or item.name not in KEEP_DIRS:
                    remove_dirs.append(item)
        else:
            if not should_keep(item, keep_tests):
                if item.name in EXTRA_REMOVE_PATTERNS or item.suffix in {'.md', '.docx'} or item.name.endswith('.bat'):
                    remove_files.append(item)
    return remove_files, remove_dirs

def main():
    parser = argparse.ArgumentParser(description='精简项目到仅网页后端运行所需文件。')
    parser.add_argument('--apply', action='store_true', help='实际执行删除操作')
    parser.add_argument('--keep-tests', action='store_true', help='保留 test 目录')
    args = parser.parse_args()

    root = Path('.')
    remove_files, remove_dirs = collect_targets(root, keep_tests=args.keep_tests)

    print('[清理] 计划删除文件:')
    for f in remove_files:
        print('  FILE', f)
    print('[清理] 计划删除目录:')
    for d in remove_dirs:
        print('  DIR ', d)

    apply_flag = args.apply or os.environ.get('CLEAN_APPLY') == '1'
    if not apply_flag:
        print('\n[INFO] 当前为 dry-run。使用 --apply 或设置环境变量 CLEAN_APPLY=1 以实际删除。')
        return

    # 实际删除
    for f in remove_files:
        try:
            f.unlink()
            print('[删除] 文件', f)
        except Exception as e:
            print('[警告] 删除失败', f, e)
    for d in remove_dirs:
        try:
            shutil.rmtree(d, ignore_errors=True)
            print('[删除] 目录', d)
        except Exception as e:
            print('[警告] 删除目录失败', d, e)
    print('[完成] 清理执行结束。')

if __name__ == '__main__':
    main()

"""msn-memories 的指令入口。"""
import importlib
import sys

COMMANDS = {
    "demo": ("demo", "用虛構的對話試玩，不需要 MSN 紀錄，也不需要模型"),
    "inventory": ("inventory", "盤點 XML 資料夾，只印統計數字"),
    "import": ("importer", "把 XML 匯入 sqlite"),
    "analyze": ("analyzer", "用本機的 Ollama 找出事件"),
    "dashboard": ("dashboard", "在瀏覽器翻看事件和對話"),
    "eval": ("evaluate", "用有標準答案的虛構對話幫模型考試"),
}


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print("用法：msn-memories <指令> [選項]\n")
        for name, (_, about) in COMMANDS.items():
            print("  %-10s %s" % (name, about))
        print("\n每個指令都可以加 -h 看說明。")
        return
    if argv[0] not in COMMANDS:
        sys.exit("沒有「%s」這個指令，執行 msn-memories -h 看有哪些。" % argv[0])
    importlib.import_module("." + COMMANDS[argv[0]][0], __package__).main(argv[1:])

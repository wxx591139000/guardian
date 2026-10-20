"""GUI 接入示例（tkinter）—— 把门禁嵌进你的界面。"""

# ---- ① 启动时 ----
import tkinter.messagebox as messagebox
from guardian.client import Guard
from myapp_config import CFG

class MyApp:
    def __init__(self, root):
        self.root = root
        self.guard = Guard(CFG, log_fn=self.push_log)

        # ★ 配置异常必须弹窗（否则客户会以为"我的码废了"）
        if self.guard.startup_warning:
            self.push_log("warn", self.guard.startup_warning)
            root.after(600, lambda: messagebox.showwarning(
                "配置文件异常",
                self.guard.startup_warning + "\n\n"
                "同一个授权码可以重复激活，不会失效。",
                parent=root))

    def push_log(self, level, text):
        print(f"[{level}] {text}")     # 换成你的日志区

    # ---- ② 受保护的动作 ----
    def on_download(self):
        ok, msg = self.guard.check_action(1, "download")
        if not ok:
            if messagebox.askyesno("需要授权", msg + "\n\n现在激活吗？",
                                   parent=self.root):
                self.open_license_dialog()
            return
        self.real_download()

    # ---- ③ 授权弹窗 ----
    def open_license_dialog(self):
        # 显示本机设备信息（客户发给你，你才能发绑定码）
        di = self.guard.device_info()
        if di["ready"]:
            print("本机设备码:", di["display"])
            print("绑定串:", di["token"])      # ← 客户发这个给你

        code = input("粘贴授权码: ").strip()   # 换成 Entry
        ok, msg = self.guard.activate(code)
        messagebox.showinfo("激活", msg, parent=self.root)

"""全屏框选识别区域；输出 {"region":[x,y,w,h]} 到 stdout，Esc 取消返回 2。"""
import json
import sys
import tkinter as tk


def main():
    root = tk.Tk()
    root.attributes("-fullscreen", True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.25)
    root.configure(bg="black")
    canvas = tk.Canvas(root, bg="black", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    canvas.create_text(40, 40, anchor="nw", fill="white", font=("Microsoft YaHei", 18),
                       text="按住鼠标左键框选视频号评论/字幕区域；Esc 取消")
    state = {"x": 0, "y": 0, "rect": None}

    def down(e):
        state["x"], state["y"] = e.x_root, e.y_root
        if state["rect"]:
            canvas.delete(state["rect"])
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#00e5ff", width=3)

    def move(e):
        if state["rect"]:
            canvas.coords(state["rect"], state["x"] - root.winfo_rootx(), state["y"] - root.winfo_rooty(),
                          e.x, e.y)

    def up(e):
        x1, y1 = state["x"], state["y"]
        x2, y2 = e.x_root, e.y_root
        x, y = min(x1, x2), min(y1, y2)
        w, h = abs(x2 - x1), abs(y2 - y1)
        root.destroy()
        if w < 40 or h < 20:
            print(json.dumps({"error": "区域太小"}, ensure_ascii=False))
            sys.exit(3)
        print(json.dumps({"region": [x, y, w, h]}, ensure_ascii=False))

    def cancel(_e=None):
        root.destroy()
        sys.exit(2)

    root.bind("<ButtonPress-1>", down)
    root.bind("<B1-Motion>", move)
    root.bind("<ButtonRelease-1>", up)
    root.bind("<Escape>", cancel)
    root.mainloop()


if __name__ == "__main__":
    main()
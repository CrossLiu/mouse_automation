# Usage:
# 1) python -m venv .venv
# 2) .\.venv\Scripts\Activate.ps1
# 3) pip install -r requirements.txt
# 4) python main.py

import threading
import time
import tkinter as tk
import ctypes
from dataclasses import dataclass
from queue import Queue, Empty
from tkinter import ttk

from pynput import keyboard, mouse

CORNER_STOP_PX = 2
LOG_THROTTLE_SECONDS = 1.0

POSITION_DISPLAY_TO_CODE = {
    "鼠标光标所在位置": "cursor",
    "指定坐标": "fixed",
    "多区域连点": "multi",
}

INTERVAL_DISPLAY_TO_CODE = {
    "高效模式(每秒10次)": "10cps",
    "极速模式(每秒100次)": "100cps",
    "自定义": "custom",
}

REPEAT_DISPLAY_TO_CODE = {
    "一直重复直到手动停止": "infinite",
    "重复次数达": "count",
    "重复时长达(秒)": "duration",
}


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


@dataclass
class ClickConfig:
    button: str  # 'left' or 'right'
    click_type: str  # 'single' or 'double'
    position_mode: str  # 'cursor' | 'fixed' | 'multi'
    fixed_pos: tuple[int, int] | None
    multi_positions: list[tuple[int, int]]
    interval_mode: str  # '10cps' | '100cps' | 'custom'
    custom_value: float
    custom_unit: str  # '次/秒' | '毫秒'
    repeat_mode: str  # 'infinite' | 'count' | 'duration'
    repeat_count: int
    repeat_seconds: float


class ClickWorker(threading.Thread):
    def __init__(self, config: ClickConfig, stop_event: threading.Event):
        super().__init__(daemon=True)
        self._config = config
        self._stop_event = stop_event
        self._mouse = mouse.Controller()
        self._interval_seconds = self._compute_interval_seconds()
        self._last_log_time = time.monotonic()
        self._batch_count = 0

    def run(self) -> None:
        start_time = time.monotonic()
        remaining = self._config.repeat_count

        while not self._stop_event.is_set():
            if self._should_stop_by_time(start_time):
                break
            if self._config.repeat_mode == "count" and remaining <= 0:
                break

            self._perform_click_batch()

            if self._config.repeat_mode == "count":
                remaining -= 1

            self._sleep_with_corner_stop(self._interval_seconds)

    def _compute_interval_seconds(self) -> float:
        if self._config.interval_mode == "10cps":
            return 0.1
        if self._config.interval_mode == "100cps":
            return 0.01
        if self._config.custom_unit == "毫秒":
            ms = max(self._config.custom_value, 1.0)
            return ms / 1000.0
        cps = max(self._config.custom_value, 0.1)
        return 1.0 / cps

    def _should_stop_by_time(self, start_time: float) -> bool:
        if self._config.repeat_mode != "duration":
            return False
        return (time.monotonic() - start_time) >= self._config.repeat_seconds

    def _perform_click_batch(self) -> None:
        button = mouse.Button.left if self._config.button == "left" else mouse.Button.right
        positions = self._get_positions_for_batch()

        if not positions:
            return

        start = time.perf_counter()
        for pos in positions:
            if self._stop_event.is_set():
                return
            if pos is not None:
                self._mouse.position = pos
            self._click_once(button)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self._log_batch_time(len(positions), elapsed_ms)

    def _log_batch_time(self, count: int, elapsed_ms: float) -> None:
        if self._config.position_mode != "multi":
            return
        self._batch_count += 1
        now = time.monotonic()
        if (now - self._last_log_time) < LOG_THROTTLE_SECONDS:
            return
        mode = self._config.position_mode
        interval_ms = self._interval_seconds * 1000.0
        print(
            f"[batch] mode={mode} points={count} elapsed_ms={elapsed_ms:.2f} "
            f"interval_ms={interval_ms:.2f} batches={self._batch_count}"
        )
        self._last_log_time = now

    def _get_positions_for_batch(self) -> list[tuple[int, int] | None]:
        if self._config.position_mode == "cursor":
            return [None]
        if self._config.position_mode == "fixed":
            return [self._config.fixed_pos] if self._config.fixed_pos else []
        return list(self._config.multi_positions)

    def _click_once(self, button: mouse.Button) -> None:
        if self._config.click_type == "single":
            self._mouse.click(button, 1)
        else:
            self._mouse.click(button, 2)

    def _sleep_with_corner_stop(self, interval: float) -> None:
        end = time.monotonic() + interval
        while time.monotonic() < end:
            if self._stop_event.is_set():
                return
            x, y = self._mouse.position
            if 0 <= x <= CORNER_STOP_PX and 0 <= y <= CORNER_STOP_PX:
                self._stop_event.set()
                return
            time.sleep(0.002)


class InputListener:
    def __init__(self, on_toggle, on_pick_position):
        self._on_toggle = on_toggle
        self._on_pick_position = on_pick_position
        self._keyboard_listener = None
        self._mouse_listener = None
        self._pick_mode = False
        self._pick_continuous = False
        self._last_toggle_time = 0.0
        self._toggle_cooldown = 0.3

    def start(self) -> None:
        self._keyboard_listener = keyboard.Listener(on_press=self._on_key_press)
        self._keyboard_listener.start()
        self._mouse_listener = mouse.Listener(on_click=self._on_mouse_click)
        self._mouse_listener.start()

    def stop(self) -> None:
        if self._keyboard_listener:
            self._keyboard_listener.stop()
        if self._mouse_listener:
            self._mouse_listener.stop()

    def enable_pick(self, continuous: bool) -> None:
        self._pick_mode = True
        self._pick_continuous = continuous

    def disable_pick(self) -> None:
        self._pick_mode = False
        self._pick_continuous = False

    def _on_key_press(self, key) -> None:
        if key == keyboard.Key.f9:
            now = time.monotonic()
            if (now - self._last_toggle_time) < self._toggle_cooldown:
                return
            self._last_toggle_time = now
            self._on_toggle()

    def _on_mouse_click(self, x, y, button, pressed) -> None:
        if not pressed:
            return
        if not self._pick_mode:
            return
        accepted = self._on_pick_position(int(x), int(y))
        if not accepted:
            return
        if not self._pick_continuous:
            self._pick_mode = False


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("洛书连点器")
        self.root.geometry("520x480")
        self.root.resizable(False, False)
        self.root.bind("<Configure>", self._on_configure)
        self._topmost_on = False

        self._stop_event = threading.Event()
        self._worker: ClickWorker | None = None
        self._queue: Queue = Queue()

        self.button_var = tk.StringVar(value="left")
        self.click_type_var = tk.StringVar(value="single")
        self.position_display_var = tk.StringVar(value="鼠标光标所在位置")
        self.interval_display_var = tk.StringVar(value="高效模式(每秒10次)")
        self.repeat_display_var = tk.StringVar(value="一直重复直到手动停止")

        self.fixed_x_var = tk.StringVar(value="0")
        self.fixed_y_var = tk.StringVar(value="0")
        self.custom_value_var = tk.StringVar(value="10")
        self.custom_unit_var = tk.StringVar(value="次/秒")
        self.repeat_count_var = tk.StringVar(value="100")
        self.repeat_seconds_var = tk.StringVar(value="10")

        self.multi_positions: list[tuple[int, int]] = []
        self.multi_positions_var = tk.StringVar(value="")
        self._multi_pick_on = False
        self._window_rect = (0, 0, 0, 0)

        self._build_ui()
        self._input_listener = InputListener(self._enqueue_toggle, self._handle_pick_position)
        self._input_listener.start()
        self._poll_queue()

    def _build_ui(self) -> None:
        pad_x = 12
        pad_y = 8

        main = ttk.Frame(self.root)
        main.pack(fill="both", expand=True, padx=pad_x, pady=pad_y)
        main.columnconfigure(1, weight=1)

        topbar = ttk.Frame(main)
        topbar.grid(row=0, column=0, columnspan=2, sticky="we", pady=(0, 6))
        ttk.Label(topbar, text="洛书").pack(side="left")
        self.topmost_button = ttk.Button(topbar, text="置顶: 关", command=self._toggle_topmost)
        self.topmost_button.pack(side="right")

        self._build_row_button(main, row=1)
        self._build_row_click_type(main, row=2)
        self._build_row_position(main, row=3)
        self._build_row_interval(main, row=6)
        self._build_row_repeat(main, row=8)
        self._build_row_control(main, row=10)

        self._refresh_position_state()
        self._refresh_interval_state()
        self._refresh_repeat_state()

    def _build_row_button(self, parent: ttk.Frame, row: int) -> None:
        ttk.Label(parent, text="鼠标按键").grid(row=row, column=0, sticky="w", pady=2)
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=1, sticky="w", pady=2)
        ttk.Radiobutton(frame, text="鼠标左键", variable=self.button_var, value="left").pack(side="left")
        ttk.Radiobutton(frame, text="鼠标右键", variable=self.button_var, value="right").pack(side="left", padx=12)

    def _build_row_click_type(self, parent: ttk.Frame, row: int) -> None:
        ttk.Label(parent, text="点击方式").grid(row=row, column=0, sticky="w", pady=2)
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=1, sticky="w", pady=2)
        ttk.Radiobutton(frame, text="单击", variable=self.click_type_var, value="single").pack(side="left")
        ttk.Radiobutton(frame, text="双击", variable=self.click_type_var, value="double").pack(side="left", padx=12)

    def _build_row_position(self, parent: ttk.Frame, row: int) -> None:
        ttk.Label(parent, text="点击位置").grid(row=row, column=0, sticky="w", pady=2)
        self.position_combo = ttk.Combobox(
            parent,
            textvariable=self.position_display_var,
            values=list(POSITION_DISPLAY_TO_CODE.keys()),
            width=22,
            state="readonly",
        )
        self.position_combo.grid(row=row, column=1, sticky="w", pady=2)
        self.position_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_position_state())

        self.position_detail_frame = ttk.Frame(parent)
        self.position_detail_frame.grid(row=row + 1, column=1, sticky="w", pady=(2, 6))

        self.fixed_detail = ttk.Frame(self.position_detail_frame)
        ttk.Label(self.fixed_detail, text="X").pack(side="left")
        self.fixed_x_entry = ttk.Entry(self.fixed_detail, textvariable=self.fixed_x_var, width=7)
        self.fixed_x_entry.pack(side="left", padx=(4, 10))
        ttk.Label(self.fixed_detail, text="Y").pack(side="left")
        self.fixed_y_entry = ttk.Entry(self.fixed_detail, textvariable=self.fixed_y_var, width=7)
        self.fixed_y_entry.pack(side="left", padx=(4, 10))
        ttk.Button(self.fixed_detail, text="选取", command=self._start_pick_position).pack(side="left")
        self.fixed_x_entry.bind("<FocusIn>", self._force_fixed_mode)
        self.fixed_y_entry.bind("<FocusIn>", self._force_fixed_mode)

        self.multi_detail = ttk.Frame(self.position_detail_frame)
        self.multi_pick_button = ttk.Button(self.multi_detail, text="选取添加", command=self._toggle_pick_position_multi)
        self.multi_pick_button.pack(side="left")
        self.multi_delete_button = ttk.Button(self.multi_detail, text="删除", command=self._delete_last_position)
        self.multi_delete_button.pack(side="left", padx=8)
        self.multi_display_entry = ttk.Entry(self.multi_detail, textvariable=self.multi_positions_var, state="readonly", width=34)
        self.multi_display_entry.pack(side="left")

    def _build_row_interval(self, parent: ttk.Frame, row: int) -> None:
        ttk.Label(parent, text="每次点击间隔时间").grid(row=row, column=0, sticky="w", pady=2)
        self.interval_combo = ttk.Combobox(
            parent,
            textvariable=self.interval_display_var,
            values=list(INTERVAL_DISPLAY_TO_CODE.keys()),
            width=22,
            state="readonly",
        )
        self.interval_combo.grid(row=row, column=1, sticky="w", pady=2)
        self.interval_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_interval_state())

        self.interval_detail = ttk.Frame(parent)
        self.interval_detail.grid(row=row + 1, column=1, sticky="w", pady=(2, 6))
        ttk.Label(self.interval_detail, text="自定义").pack(side="left")
        self.custom_value_entry = ttk.Entry(self.interval_detail, textvariable=self.custom_value_var, width=10)
        self.custom_value_entry.pack(side="left", padx=6)
        self.custom_unit_combo = ttk.Combobox(self.interval_detail, textvariable=self.custom_unit_var, values=["次/秒", "毫秒"], width=6, state="readonly")
        self.custom_unit_combo.pack(side="left")

    def _build_row_repeat(self, parent: ttk.Frame, row: int) -> None:
        ttk.Label(parent, text="重复次数或时长").grid(row=row, column=0, sticky="w", pady=2)
        self.repeat_combo = ttk.Combobox(
            parent,
            textvariable=self.repeat_display_var,
            values=list(REPEAT_DISPLAY_TO_CODE.keys()),
            width=22,
            state="readonly",
        )
        self.repeat_combo.grid(row=row, column=1, sticky="w", pady=2)
        self.repeat_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_repeat_state())

        self.repeat_detail = ttk.Frame(parent)
        self.repeat_detail.grid(row=row + 1, column=1, sticky="w", pady=(2, 6))
        self.repeat_detail_label = ttk.Label(self.repeat_detail, text="重复次数")
        self.repeat_detail_label.pack(side="left")
        self.repeat_value_entry = ttk.Entry(self.repeat_detail, width=10)
        self.repeat_value_entry.pack(side="left", padx=6)

    def _build_row_control(self, parent: ttk.Frame, row: int) -> None:
        ttk.Label(parent, text="开始/停止 快捷键 F9").grid(row=row, column=0, sticky="w", pady=8)
        control = ttk.Frame(parent)
        control.grid(row=row, column=1, sticky="w", pady=8)
        self.toggle_button = ttk.Button(control, text="开始", command=self._toggle_start_stop, width=10)
        self.toggle_button.pack(side="left")
        self.status_label = ttk.Label(control, text="已停止")
        self.status_label.pack(side="left", padx=10)

    def _position_mode_code(self) -> str:
        return POSITION_DISPLAY_TO_CODE.get(self.position_display_var.get(), "cursor")

    def _interval_mode_code(self) -> str:
        return INTERVAL_DISPLAY_TO_CODE.get(self.interval_display_var.get(), "10cps")

    def _repeat_mode_code(self) -> str:
        return REPEAT_DISPLAY_TO_CODE.get(self.repeat_display_var.get(), "infinite")

    def _refresh_position_state(self) -> None:
        mode = self._position_mode_code()
        if mode == "fixed":
            self.fixed_detail.pack(side="left")
            self.multi_detail.pack_forget()
        elif mode == "multi":
            self.fixed_detail.pack_forget()
            self.multi_detail.pack(side="left")
        else:
            self.fixed_detail.pack_forget()
            self.multi_detail.pack_forget()
        if mode != "multi" and self._multi_pick_on:
            self._multi_pick_on = False
            self._input_listener.disable_pick()
            self.multi_pick_button.configure(text="选取添加")

    def _refresh_interval_state(self) -> None:
        mode = self._interval_mode_code()
        state = "normal" if mode == "custom" else "disabled"
        self.custom_value_entry.configure(state=state)
        self.custom_unit_combo.configure(state="readonly" if mode == "custom" else "disabled")

    def _refresh_repeat_state(self) -> None:
        mode = self._repeat_mode_code()
        if mode == "count":
            self.repeat_detail_label.configure(text="重复次数")
            self.repeat_value_entry.configure(state="normal")
            self.repeat_value_entry.delete(0, tk.END)
            self.repeat_value_entry.insert(0, self.repeat_count_var.get())
        elif mode == "duration":
            self.repeat_detail_label.configure(text="重复时长(秒)")
            self.repeat_value_entry.configure(state="normal")
            self.repeat_value_entry.delete(0, tk.END)
            self.repeat_value_entry.insert(0, self.repeat_seconds_var.get())
        else:
            self.repeat_detail_label.configure(text="参数")
            self.repeat_value_entry.configure(state="disabled")

    def _start_pick_position(self) -> None:
        self.position_display_var.set("指定坐标")
        self._refresh_position_state()
        self.status_label.configure(text="请点击选取坐标...")
        self._update_window_rect()
        self._input_listener.enable_pick(continuous=False)

    def _toggle_pick_position_multi(self) -> None:
        self.position_display_var.set("多区域连点")
        self._refresh_position_state()
        if not self._multi_pick_on:
            self._multi_pick_on = True
            self.status_label.configure(text="连续选取中，点击可多次添加...")
            self.multi_pick_button.configure(text="停止选取")
            self._update_window_rect()
            self._input_listener.enable_pick(continuous=True)
        else:
            self._multi_pick_on = False
            self.status_label.configure(text="已停止选取")
            self.multi_pick_button.configure(text="选取添加")
            self._input_listener.disable_pick()

    def _delete_last_position(self) -> None:
        if self.multi_positions:
            self.multi_positions.pop()
            self._update_multi_display()

    def _handle_pick_position(self, x: int, y: int) -> bool:
        if not self._is_outside_window(x, y):
            self._queue.put(("hint", "请在窗口外点击"))
            return False
        self._queue.put(("pick", x, y))
        return True

    def _enqueue_toggle(self) -> None:
        self._queue.put(("toggle",))

    def _apply_picked_position(self, x: int, y: int) -> None:
        if self._position_mode_code() == "fixed":
            self.fixed_x_var.set(str(x))
            self.fixed_y_var.set(str(y))
        elif self._position_mode_code() == "multi":
            self._append_multi_position(x, y)
        self.status_label.configure(text=f"已选取: {x}, {y}")

    def _append_multi_position(self, x: int, y: int) -> None:
        self.multi_positions.append((x, y))
        self._update_multi_display()

    def _update_multi_display(self) -> None:
        if not self.multi_positions:
            self.multi_positions_var.set("")
            return
        joined = " | ".join(f"{x},{y}" for x, y in self.multi_positions)
        self.multi_positions_var.set(joined)

    def _toggle_start_stop(self) -> None:
        if self._worker and self._worker.is_alive():
            self._stop_worker()
        else:
            self._start_worker()

    def _start_worker(self) -> None:
        config = self._build_config()
        if config is None:
            return
        ctrl = mouse.Controller()
        cur_x, cur_y = ctrl.position
        if config.position_mode == "cursor":
            print(f"[start] mode=cursor pos={cur_x},{cur_y}")
        elif config.position_mode == "fixed":
            print(f"[start] mode=fixed pos={config.fixed_pos} cur={cur_x},{cur_y}")
        else:
            print(f"[start] mode=multi points={config.multi_positions} cur={cur_x},{cur_y}")
        self._stop_event.clear()
        self._worker = ClickWorker(config, self._stop_event)
        self._worker.start()
        self.status_label.configure(text="运行中...")
        self.toggle_button.configure(text="停止")

    def _stop_worker(self) -> None:
        self._stop_event.set()
        self.status_label.configure(text="已停止")
        self.toggle_button.configure(text="开始")
        if self._multi_pick_on:
            self._multi_pick_on = False
            self._input_listener.disable_pick()
            self.multi_pick_button.configure(text="选取添加")

    def _build_config(self) -> ClickConfig | None:
        try:
            fixed_x = int(float(self.fixed_x_var.get()))
            fixed_y = int(float(self.fixed_y_var.get()))
        except ValueError:
            fixed_x, fixed_y = 0, 0

        try:
            custom_value = float(self.custom_value_var.get())
        except ValueError:
            custom_value = 10.0

        try:
            repeat_value = float(self.repeat_value_entry.get())
        except ValueError:
            repeat_value = 1.0

        interval_mode = self._interval_mode_code()
        repeat_mode = self._repeat_mode_code()
        position_mode = self._position_mode_code()

        repeat_count = int(repeat_value) if repeat_mode == "count" else 1
        repeat_seconds = float(repeat_value) if repeat_mode == "duration" else 1.0

        config = ClickConfig(
            button=self.button_var.get(),
            click_type=self.click_type_var.get(),
            position_mode=position_mode,
            fixed_pos=(fixed_x, fixed_y),
            multi_positions=list(self.multi_positions),
            interval_mode=interval_mode,
            custom_value=custom_value,
            custom_unit=self.custom_unit_var.get(),
            repeat_mode=repeat_mode,
            repeat_count=max(repeat_count, 1),
            repeat_seconds=max(repeat_seconds, 0.1),
        )

        if config.position_mode == "multi" and not config.multi_positions:
            self.status_label.configure(text="多区域坐标为空")
            return None

        if config.position_mode == "fixed" and config.fixed_pos is None:
            self.status_label.configure(text="指定坐标无效")
            return None

        return config

    def _poll_queue(self) -> None:
        self._window_rect = self._get_window_rect()
        try:
            while True:
                item = self._queue.get_nowait()
                if item[0] == "pick":
                    _, x, y = item
                    self._apply_picked_position(x, y)
                elif item[0] == "toggle":
                    self._toggle_start_stop()
                elif item[0] == "hint":
                    _, msg = item
                    self.status_label.configure(text=msg)
        except Empty:
            pass
        if self._worker and not self._worker.is_alive() and self.toggle_button.cget("text") == "停止":
            self._stop_worker()
        self.root.after(50, self._poll_queue)

    def _is_outside_window(self, x: int, y: int) -> bool:
        left, top, right, bottom = self._window_rect
        return not (left <= x <= right and top <= y <= bottom)

    def _get_window_rect(self) -> tuple[int, int, int, int]:
        try:
            left = int(self.root.winfo_rootx())
            top = int(self.root.winfo_rooty())
            right = left + int(self.root.winfo_width())
            bottom = top + int(self.root.winfo_height())
            return (left, top, right, bottom)
        except tk.TclError:
            return self._window_rect

    def _update_window_rect(self) -> None:
        try:
            self.root.update_idletasks()
        except tk.TclError:
            return
        self._window_rect = self._get_window_rect()

    def _on_configure(self, _event) -> None:
        self._window_rect = self._get_window_rect()

    def _force_fixed_mode(self, _event) -> None:
        if self.position_display_var.get() != "指定坐标":
            self.position_display_var.set("指定坐标")
            self._refresh_position_state()

    def _toggle_topmost(self) -> None:
        self._topmost_on = not self._topmost_on
        self.root.attributes("-topmost", self._topmost_on)
        self.topmost_button.configure(text="置顶: 开" if self._topmost_on else "置顶: 关")

    def on_close(self) -> None:
        self._input_listener.stop()
        self._stop_event.set()
        self.root.destroy()


if __name__ == "__main__":
    _enable_dpi_awareness()
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()

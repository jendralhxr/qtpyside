import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

DEFAULT_AMPLITUDE_FACTOR = 4.0


def detect_voice_windows(
    samples: np.ndarray,
    sample_rate: int,
    amplitude_factor: float = DEFAULT_AMPLITUDE_FACTOR,
    frame_ms: float = 25.0,
    hop_ms: float = 10.0,
    min_speech_ms: float = 150.0,
    hangover_ms: float = 250.0,
    noise_percentile: float = 15.0,
) -> tuple[list[tuple[int, int]], float, float]:
    """
    Detect voice segments exceeding `amplitude_factor * background_noise_rms`.
    Returns (windows_in_samples, noise_rms, threshold_rms).
    """
    if samples.size == 0 or sample_rate <= 0:
        return [], 0.0, 0.0

    mono = samples.mean(axis=1) if samples.ndim > 1 else samples
    mono = mono.astype(np.float64)

    frame_len = max(1, int(round(sample_rate * frame_ms / 1000.0)))
    hop_len = max(1, int(round(sample_rate * hop_ms / 1000.0)))

    if len(mono) < frame_len:
        rms = np.array([np.sqrt(np.mean(mono**2) + 1e-12)])
        frame_centers = np.array([len(mono) // 2])
    else:
        num_frames = 1 + (len(mono) - frame_len) // hop_len
        shape = (num_frames, frame_len)
        strides = (mono.strides[0] * hop_len, mono.strides[0])
        frames = np.lib.stride_tricks.as_strided(mono, shape=shape, strides=strides)
        rms = np.sqrt(np.mean(frames**2, axis=1) + 1e-12)
        frame_centers = np.arange(num_frames) * hop_len + frame_len // 2

    active_rms = rms[rms > 1e-7]
    if active_rms.size == 0:
        return [], 0.0, 0.0

    noise_rms = float(np.percentile(active_rms, noise_percentile))
    threshold_rms = max(noise_rms * amplitude_factor, 1e-6)

    above = rms > threshold_rms

    hangover_frames = int(round(hangover_ms / hop_ms))
    sustained = np.zeros_like(above)
    hold_left = 0
    for i, is_voice in enumerate(above):
        if is_voice:
            sustained[i] = True
            hold_left = hangover_frames
        elif hold_left > 0:
            sustained[i] = True
            hold_left -= 1
        else:
            sustained[i] = False

    min_frames = max(1, int(round(min_speech_ms / hop_ms)))
    windows: list[tuple[int, int]] = []
    in_seg = False
    seg_start_f = 0

    for i, flag in enumerate(sustained):
        if flag and not in_seg:
            seg_start_f = i
            in_seg = True
        elif not flag and in_seg:
            if (i - seg_start_f) >= min_frames:
                s_idx = max(0, int(frame_centers[seg_start_f] - frame_len // 2))
                e_idx = min(len(mono), int(frame_centers[i - 1] + frame_len // 2))
                windows.append((s_idx, e_idx))
            in_seg = False

    if in_seg and (len(sustained) - seg_start_f) >= min_frames:
        s_idx = max(0, int(frame_centers[seg_start_f] - frame_len // 2))
        e_idx = len(mono)
        windows.append((s_idx, e_idx))

    merged: list[tuple[int, int]] = []
    for s_idx, e_idx in windows:
        if merged and s_idx <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e_idx))
        else:
            merged.append((s_idx, e_idx))

    return merged, noise_rms, threshold_rms


def read_audio_file(path: str) -> tuple[np.ndarray, int]:
    try:
        data, sr = sf.read(path, always_2d=False)
        return np.asarray(data, dtype=np.float32), int(sr)
    except Exception:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_wav = tmp.name
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-i", path, "-acodec", "pcm_f32le", tmp_wav],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            data, sr = sf.read(tmp_wav, always_2d=False)
            return np.asarray(data, dtype=np.float32), int(sr)
        finally:
            if os.path.exists(tmp_wav):
                os.remove(tmp_wav)


def write_clip_file(clip_data: np.ndarray, sample_rate: int, out_path: str, ext: str):
    ext_clean = ext.lstrip(".").lower()
    if ext_clean in ("wav", "flac", "ogg"):
        sf.write(out_path, clip_data, sample_rate)
        return

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_wav = tmp.name
    try:
        sf.write(tmp_wav, clip_data, sample_rate)
        subprocess.run(
            ["ffmpeg", "-y", "-i", tmp_wav, out_path],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        if os.path.exists(tmp_wav):
            os.remove(tmp_wav)


def run_cli(input_file: str):
    if not os.path.isfile(input_file):
        print(f"Error: File not found: {input_file}", file=sys.stderr)
        sys.exit(1)

    samples, sample_rate = read_audio_file(input_file)
    windows, noise_rms, threshold_rms = detect_voice_windows(
        samples=samples,
        sample_rate=sample_rate,
        amplitude_factor=DEFAULT_AMPLITUDE_FACTOR,
    )

    out_dir = Path("clipped")
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = Path(input_file).stem
    ext = Path(input_file).suffix.lstrip(".") or "wav"

    print(
        f"Input: {input_file} | Factor: {DEFAULT_AMPLITUDE_FACTOR:.2f} | "
        f"Noise RMS: {noise_rms:.5f} | Threshold: {threshold_rms:.5f} | Windows: {len(windows)}"
    )

    for idx, (s_idx, e_idx) in enumerate(windows, start=1):
        clip_data = samples[s_idx:e_idx]
        out_path = out_dir / f"{stem}_window_{idx}.{ext}"
        write_clip_file(clip_data, sample_rate, str(out_path), ext)
        print(f"Saved {out_path} ({s_idx / sample_rate:.2f}s - {e_idx / sample_rate:.2f}s)")


def launch_gui():
    import matplotlib

    matplotlib.use("QtAgg")
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    from matplotlib.figure import Figure
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QDial,
        QDoubleSpinBox,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QListWidget,
        QMainWindow,
        QMessageBox,
        QPushButton,
        QSpinBox,
        QVBoxLayout,
        QWidget,
    )

    class WaveformCanvas(FigureCanvasQTAgg):
        def __init__(self, on_window_clicked, parent=None):
            self.on_window_clicked = on_window_clicked
            self.fig = Figure(figsize=(9, 4), dpi=100)
            self.ax = self.fig.add_subplot(111)
            self.fig.subplots_adjust(left=0.07, right=0.98, top=0.90, bottom=0.14)
            super().__init__(self.fig)
            self.setParent(parent)

            self._sample_rate = 0
            self._windows: list[tuple[int, int]] = []
            self.mpl_connect("button_press_event", self._on_click)

        def _on_click(self, event):
            if event.inaxes != self.ax or event.xdata is None or self._sample_rate <= 0:
                return
            click_sample = int(round(event.xdata * self._sample_rate))
            for idx, (s_idx, e_idx) in enumerate(self._windows):
                if s_idx <= click_sample <= e_idx:
                    self.on_window_clicked(idx)
                    return

        def plot_waveform(
            self,
            samples: np.ndarray | None,
            sample_rate: int,
            windows: list[tuple[int, int]],
            threshold_rms: float = 0.0,
            selected_idx: int | None = None,
        ):
            self._sample_rate = sample_rate
            self._windows = windows
            self.ax.clear()

            if samples is None or samples.size == 0 or sample_rate <= 0:
                self.ax.set_title("Load an audio file to inspect waveform and clip windows")
                self.ax.set_xlabel("Time (s)")
                self.ax.set_ylabel("Amplitude")
                self.ax.grid(True, alpha=0.25)
                self.draw_idle()
                return

            mono = samples.mean(axis=1) if samples.ndim > 1 else samples
            n_samples = len(mono)
            duration = n_samples / sample_rate

            max_pts = 12000
            if n_samples > max_pts:
                step = max(1, n_samples // max_pts)
                trimmed = mono[: (n_samples // step) * step].reshape(-1, step)
                mins = trimmed.min(axis=1)
                maxs = trimmed.max(axis=1)
                t_env = np.linspace(0, duration, len(mins))
                self.ax.fill_between(
                    t_env, mins, maxs, color="#5c7cfa", alpha=0.75, linewidth=0.4, label="Waveform"
                )
            else:
                t_vec = np.linspace(0, duration, n_samples)
                self.ax.plot(t_vec, mono, color="#5c7cfa", linewidth=0.6, alpha=0.85, label="Waveform")

            if threshold_rms > 0:
                self.ax.axhline(
                    threshold_rms,
                    color="#f59f00",
                    linestyle="--",
                    linewidth=1.0,
                    alpha=0.8,
                    label="Threshold",
                )
                self.ax.axhline(-threshold_rms, color="#f59f00", linestyle="--", linewidth=1.0, alpha=0.8)

            added_start_label = False
            added_stop_label = False
            added_win_label = False
            y_top = self.ax.get_ylim()[1] if self.ax.get_ylim()[1] != 0 else 0.8

            for idx, (s_idx, e_idx) in enumerate(windows):
                t_start = s_idx / sample_rate
                t_stop = e_idx / sample_rate
                is_selected = selected_idx == idx

                self.ax.axvspan(
                    t_start,
                    t_stop,
                    color="#40c057" if is_selected else "#74c0fc",
                    alpha=0.32 if is_selected else 0.18,
                    label="Clip Window" if not added_win_label else None,
                )
                added_win_label = True

                self.ax.axvline(
                    t_start,
                    color="blue",
                    linestyle="-",
                    linewidth=1.8 if is_selected else 1.3,
                    label="Start" if not added_start_label else None,
                )
                added_start_label = True

                self.ax.axvline(
                    t_stop,
                    color="red",
                    linestyle="-",
                    linewidth=1.8 if is_selected else 1.3,
                    label="Stop" if not added_stop_label else None,
                )
                added_stop_label = True

                self.ax.text(
                    t_start,
                    y_top,
                    f" #{idx + 1}",
                    color="#1971c2" if not is_selected else "#2b8a3e",
                    fontsize=8,
                    fontweight="bold",
                    va="top",
                )

            self.ax.set_xlim(0, duration)
            self.ax.set_title(
                f"Windows Detected: {len(windows)}  |  Duration: {duration:.2f}s  |  Click a window to play"
            )
            self.ax.set_xlabel("Time (s)")
            self.ax.set_ylabel("Amplitude")
            self.ax.grid(True, alpha=0.25)
            self.ax.legend(loc="upper right", fontsize=8, framealpha=0.85)
            self.draw_idle()

    class AudioClipperWindow(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Voice-Triggered Audio Clipper (PySide6)")
            self.resize(1120, 700)

            self.audio_path: str | None = None
            self.samples: np.ndarray | None = None
            self.sample_rate: int = 0
            self.windows: list[tuple[int, int]] = []
            self.selected_idx: int | None = None

            self._play_proc: subprocess.Popen | None = None
            self._tmp_play_wav: str | None = None

            self._build_ui()

        def _build_ui(self):
            central = QWidget()
            self.setCentralWidget(central)
            main_layout = QVBoxLayout(central)

            top_bar = QHBoxLayout()
            self.btn_load = QPushButton("Open Audio File...")
            self.btn_load.clicked.connect(self.load_audio)
            self.lbl_file = QLabel("No file loaded")
            self.lbl_file.setStyleSheet("color: #555;")

            self.btn_stop_play = QPushButton("Stop Playback")
            self.btn_stop_play.setEnabled(False)
            self.btn_stop_play.clicked.connect(self.stop_playback)

            self.btn_export = QPushButton("Export All Windows")
            self.btn_export.setEnabled(False)
            self.btn_export.clicked.connect(self.export_windows)

            top_bar.addWidget(self.btn_load)
            top_bar.addWidget(self.lbl_file, stretch=1)
            top_bar.addWidget(self.btn_stop_play)
            top_bar.addWidget(self.btn_export)
            main_layout.addLayout(top_bar)

            middle_layout = QHBoxLayout()
            self.canvas = WaveformCanvas(on_window_clicked=self.select_and_play_window, parent=self)
            self.canvas.plot_waveform(None, 0, [])
            middle_layout.addWidget(self.canvas, stretch=4)

            list_panel = QVBoxLayout()
            list_header = QLabel("Clip Windows (Click to Play)")
            list_header.setStyleSheet("font-weight: bold;")
            self.win_list = QListWidget()
            self.win_list.itemClicked.connect(self._on_list_item_clicked)
            list_panel.addWidget(list_header)
            list_panel.addWidget(self.win_list, stretch=1)
            middle_layout.addLayout(list_panel, stretch=1)

            main_layout.addLayout(middle_layout, stretch=1)

            controls_layout = QHBoxLayout()

            dial_box = QVBoxLayout()
            dial_label = QLabel("Temporal Amplitude Factor")
            dial_label.setAlignment(Qt.AlignCenter)
            dial_label.setStyleSheet("font-weight: bold;")

            self.dial = QDial()
            self.dial.setMinimum(10)
            self.dial.setMaximum(100)
            self.dial.setValue(int(round(DEFAULT_AMPLITUDE_FACTOR * 10.0)))
            self.dial.setNotchesVisible(True)
            self.dial.setFixedSize(95, 95)
            self.dial.valueChanged.connect(self.on_dial_changed)

            self.spin_factor = QDoubleSpinBox()
            self.spin_factor.setRange(0.5, 25.0)
            self.spin_factor.setSingleStep(0.1)
            self.spin_factor.setDecimals(2)
            self.spin_factor.setValue(DEFAULT_AMPLITUDE_FACTOR)
            self.spin_factor.valueChanged.connect(self.on_spin_changed)

            dial_box.addWidget(dial_label)
            dial_box.addWidget(self.dial, alignment=Qt.AlignHCenter)
            dial_box.addWidget(self.spin_factor, alignment=Qt.AlignHCenter)
            controls_layout.addLayout(dial_box)

            params_box = QVBoxLayout()

            row1 = QHBoxLayout()
            row1.addWidget(QLabel("Hangover / Quiet Hold (ms):"))
            self.spin_hangover = QSpinBox()
            self.spin_hangover.setRange(0, 2000)
            self.spin_hangover.setSingleStep(50)
            self.spin_hangover.setValue(250)
            self.spin_hangover.valueChanged.connect(self.recompute_windows)
            row1.addWidget(self.spin_hangover)

            row1.addWidget(QLabel("Min Window (ms):"))
            self.spin_min_dur = QSpinBox()
            self.spin_min_dur.setRange(20, 5000)
            self.spin_min_dur.setSingleStep(25)
            self.spin_min_dur.setValue(150)
            self.spin_min_dur.valueChanged.connect(self.recompute_windows)
            row1.addWidget(self.spin_min_dur)

            row2 = QHBoxLayout()
            row2.addWidget(QLabel("Output Format:"))
            self.combo_format = QComboBox()
            self.combo_format.addItems(["Same as input", "wav", "mp3", "m4a"])
            row2.addWidget(self.combo_format)

            self.lbl_stats = QLabel("Noise RMS: -  |  Threshold: -  |  Windows: 0")
            self.lbl_stats.setStyleSheet("font-family: monospace;")

            params_box.addLayout(row1)
            params_box.addLayout(row2)
            params_box.addWidget(self.lbl_stats)
            controls_layout.addLayout(params_box, stretch=1)

            main_layout.addLayout(controls_layout)

        @staticmethod
        def _pick_player_cmd(wav_path: str) -> list[str] | None:
            candidates = [
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", wav_path],
                ["paplay", wav_path],
                ["aplay", "-q", wav_path],
            ]
            for cmd in candidates:
                if shutil.which(cmd[0]) is not None:
                    return cmd
            return None

        def _on_list_item_clicked(self, item):
            idx = self.win_list.row(item)
            if 0 <= idx < len(self.windows):
                self.select_and_play_window(idx)

        def select_and_play_window(self, idx: int):
            if self.samples is None or self.sample_rate <= 0 or not (0 <= idx < len(self.windows)):
                return

            self.stop_playback()
            self.selected_idx = idx
            self.win_list.blockSignals(True)
            self.win_list.setCurrentRow(idx)
            self.win_list.blockSignals(False)

            s_idx, e_idx = self.windows[idx]
            clip_data = self.samples[s_idx:e_idx]
            if clip_data.size == 0:
                return

            tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            tmp_path = tmp.name
            tmp.close()
            sf.write(tmp_path, clip_data, self.sample_rate)
            self._tmp_play_wav = tmp_path

            cmd = self._pick_player_cmd(tmp_path)
            if cmd is None:
                QMessageBox.warning(
                    self,
                    "No Audio Player Found",
                    "Install ffmpeg (for ffplay) or PulseAudio/ALSA utilities (paplay/aplay) to preview clips.",
                )
                return

            self._play_proc = subprocess.Popen(cmd)
            self.btn_stop_play.setEnabled(True)

            t_start = s_idx / self.sample_rate
            t_stop = e_idx / self.sample_rate
            self.lbl_stats.setText(
                f"Playing Window #{idx + 1} ({t_start:.2f}s - {t_stop:.2f}s)  |  Windows: {len(self.windows)}"
            )

            _, _, threshold_rms = detect_voice_windows(
                samples=self.samples,
                sample_rate=self.sample_rate,
                amplitude_factor=self.spin_factor.value(),
                hangover_ms=float(self.spin_hangover.value()),
                min_speech_ms=float(self.spin_min_dur.value()),
            )
            self.canvas.plot_waveform(
                self.samples,
                self.sample_rate,
                self.windows,
                threshold_rms=threshold_rms,
                selected_idx=self.selected_idx,
            )

        def stop_playback(self):
            if self._play_proc is not None and self._play_proc.poll() is None:
                self._play_proc.terminate()
                try:
                    self._play_proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    self._play_proc.kill()
            self._play_proc = None

            if self._tmp_play_wav and os.path.exists(self._tmp_play_wav):
                try:
                    os.remove(self._tmp_play_wav)
                except OSError:
                    pass
            self._tmp_play_wav = None
            self.btn_stop_play.setEnabled(False)

        def on_dial_changed(self, val: int):
            factor = val / 10.0
            self.spin_factor.blockSignals(True)
            self.spin_factor.setValue(factor)
            self.spin_factor.blockSignals(False)
            self.recompute_windows()

        def on_spin_changed(self, val: float):
            dial_val = int(round(val * 10.0))
            self.dial.blockSignals(True)
            if self.dial.minimum() <= dial_val <= self.dial.maximum():
                self.dial.setValue(dial_val)
            self.dial.blockSignals(False)
            self.recompute_windows()

        def load_audio(self):
            path, _ = QFileDialog.getOpenFileName(
                self,
                "Select Audio Recording",
                "",
                "Audio Files (*.wav *.mp3 *.m4a *.aac *.ogg *.flac);;All Files (*)",
            )
            if not path:
                return

            try:
                samples, sr = read_audio_file(path)
            except Exception as exc:
                QMessageBox.critical(self, "Error Loading Audio", f"Could not read audio file:\n{exc}")
                return

            self.stop_playback()
            self.selected_idx = None
            self.audio_path = path
            self.samples = samples
            self.sample_rate = sr
            self.lbl_file.setText(os.path.basename(path))
            self.btn_export.setEnabled(True)
            self.recompute_windows()

        def recompute_windows(self):
            if self.samples is None or self.sample_rate <= 0:
                return

            factor = self.spin_factor.value()
            hangover_ms = float(self.spin_hangover.value())
            min_dur_ms = float(self.spin_min_dur.value())

            windows, noise_rms, threshold_rms = detect_voice_windows(
                samples=self.samples,
                sample_rate=self.sample_rate,
                amplitude_factor=factor,
                hangover_ms=hangover_ms,
                min_speech_ms=min_dur_ms,
            )
            self.windows = windows
            if self.selected_idx is not None and self.selected_idx >= len(self.windows):
                self.selected_idx = None

            self.win_list.clear()
            for i, (s_idx, e_idx) in enumerate(self.windows, start=1):
                t_start = s_idx / self.sample_rate
                t_stop = e_idx / self.sample_rate
                dur = t_stop - t_start
                self.win_list.addItem(f"Window #{i}: {t_start:.2f}s - {t_stop:.2f}s ({dur:.2f}s)")

            self.lbl_stats.setText(
                f"Noise RMS: {noise_rms:.5f}  |  Threshold: {threshold_rms:.5f}  |  Windows: {len(windows)}"
            )
            self.canvas.plot_waveform(
                self.samples,
                self.sample_rate,
                self.windows,
                threshold_rms=threshold_rms,
                selected_idx=self.selected_idx,
            )

        def export_windows(self):
            if not self.audio_path or self.samples is None or not self.windows:
                QMessageBox.information(self, "No Windows", "There are no detected clip windows to export.")
                return

            out_dir = QFileDialog.getExistingDirectory(
                self, "Select Output Folder", os.path.dirname(self.audio_path)
            )
            if not out_dir:
                return

            stem, orig_ext = os.path.splitext(os.path.basename(self.audio_path))
            chosen = self.combo_format.currentText()
            ext = orig_ext.lstrip(".") if chosen == "Same as input" else chosen

            saved_files = []
            try:
                for idx, (s_idx, e_idx) in enumerate(self.windows, start=1):
                    clip_data = self.samples[s_idx:e_idx]
                    out_name = f"{stem}_window_{idx}.{ext}"
                    out_path = os.path.join(out_dir, out_name)
                    write_clip_file(clip_data, self.sample_rate, out_path, ext)
                    saved_files.append(out_name)
            except Exception as exc:
                QMessageBox.critical(self, "Export Error", f"Failed while exporting windows:\n{exc}")
                return

            QMessageBox.information(
                self,
                "Export Complete",
                f"Saved {len(saved_files)} clip window(s) to:\n{out_dir}",
            )

        def closeEvent(self, event):
            self.stop_playback()
            super().closeEvent(event)

    app = QApplication(sys.argv)
    win = AudioClipperWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_cli(sys.argv[1])
    else:
        launch_gui()
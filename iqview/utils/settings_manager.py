from PyQt6.QtCore import QSettings

class SettingsManager:
    """
    Manages application settings and persistence using QSettings.
    """
    DEFAULT_SETTINGS = {
        "core/fc": 0.0,
        "core/fs": 1e6,
        "core/fft_size": 1024,
        "core/overlap": 100.0,
        "core/window_type": "Hamming",
        "core/type": "complex64",
        "core/filter_type": "Elliptic",
        "core/filter_order": 8,
        "core/filter_ripple": 0.1,
        "core/filter_stopband": 60.0,
        "core/filter_taps": 101,
        "core/fir_window": "Hamming",
        "core/filter_bessel_norm": "phase",
        "core/extension_mapping": {
            # SigMF recordings
            '.sigmf-meta': 'sigmf',
            '.sigmf-data': 'sigmf',
            # Complex 32-bit float (GNU Radio, osmocom_fft)
            '.cf32': 'complex64',
            '.fc32': 'complex64',
            '.cfile': 'complex64',
            '.32fc': 'complex64',
            '.bin': 'complex64',
            '.iq': 'complex64',
            # Complex 64-bit float
            '.cf64': 'complex128',
            '.fc64': 'complex128',
            '.64fc': 'complex128',
            # Complex 32-bit signed int (SDRAngel)
            '.cs32': 'cs32',
            '.sc32': 'cs32',
            '.c32': 'cs32',
            # Complex 16-bit signed int (BladeRF)
            '.cs16': 'cs16',
            '.sc16': 'cs16',
            '.c16': 'cs16',
            '.16tc': 'cs16',
            '.16sc': 'cs16',
            # Complex 8-bit signed int (HackRF)
            '.cs8': 'cs8',
            '.sc8': 'cs8',
            '.c8': 'cs8',
            # Complex 8-bit unsigned int (RTL-SDR)
            '.cu8': 'cu8',
            '.uc8': 'cu8',
            # Real 32-bit float
            '.f32': 'float32',
            '.32f': 'float32',
            # Real 64-bit float (MATLAB)
            '.f64': 'float64',
            '.64f': 'float64',
            # Real integer formats
            '.s16': 's16',
            '.s8': 's8',
            '.u8': 'u8',
            # Hardware / container formats
            '.mat': 'mat',
            '.r3f': 'r3f',
            # Audio formats — loaded via soundfile/scipy, sample rate from header
            '.wav': 'audio',
            '.flac': 'audio',
            '.ogg': 'audio',
            '.oga': 'audio',
            '.aiff': 'audio',
            '.aif': 'audio',
            '.aifc': 'audio',
            '.au': 'audio',
            '.snd': 'audio',
            '.w64': 'audio',
            '.rf64': 'audio',
            '.caf': 'audio',
            '.sd2': 'audio',
        },
        "core/time_plots": [
            "magnitude [dB]",
            "Real",
            "Imaginary",
            "instant frequency"
        ],
        "core/inst_freq_filter_len": 7,
        "core/frequency_plots": [
            "power spectrum density (PSD)",
            "magnitude [dBFS]",
            "magnitude"
        ],
        "core/psd_algorithm": "Welch",
        "core/lazy_rendering": True,
        "ui/theme": "Light",
        "ui/colormap": "turbo",
        "ui/colormap_reversed": False,
        "ui/waterfall": False,
        
        # Dark Theme Styles
        "ui/dark/time_marker_color": "#00ff66",
        "ui/dark/time_marker_style": "DashLine",
        "ui/dark/freq_marker_color": "#ffaa00",
        "ui/dark/freq_marker_style": "DashLine",
        "ui/dark/zoom_box_color": "#ffffff",
        "ui/dark/zoom_box_style": "DashLine",

        # Light Theme Styles
        "ui/light/time_marker_color": "#00b341",
        "ui/light/time_marker_style": "DashLine",
        "ui/light/freq_marker_color": "#e67300",
        "ui/light/freq_marker_style": "DashLine",
        "ui/light/zoom_box_color": "#000000",
        "ui/light/zoom_box_style": "DashLine",

        # Grid Settings (axis background grid)
        "ui/grid_enabled": False,
        "ui/grid_alpha": 30,
        "ui/axis_font_size": 10,
        "ui/label_precision": 6,
        "ui/show_inv_time": False,
        
        # Dark Axis Grid
        "ui/dark/grid_color": "#c8c8ff",
        "ui/dark/grid_style": "SolidLine",
        
        # Light Axis Grid
        "ui/light/grid_color": "#000000",
        "ui/light/grid_style": "SolidLine",

        # Marker Grid (cyclic continuation lines)
        "ui/marker_grid_alpha": 50,
        "ui/marker_grid_width": 1,

        # Dark Marker Grid
        "ui/dark/marker_grid_color": "#c8c8ff",
        "ui/dark/marker_grid_style": "SolidLine",

        # Light Marker Grid
        "ui/light/marker_grid_color": "#0000cc",
        "ui/light/marker_grid_style": "SolidLine",

        # Keybinds — Navigation & View (Hold / Action)
        "keybinds/zoom_mode": "Ctrl",
        "keybinds/move_mode": "Space",
        "keybinds/reset_zoom": "R",
        "keybinds/undo_zoom": "Ctrl+Z",
        "keybinds/clear_markers": "Backspace",
        "keybinds/open_settings": "I",
        "keybinds/open_logs": "L",

        # Keybinds — Marker Modes
        "keybinds/time_markers": "T",
        "keybinds/time_endless_markers": "E",
        "keybinds/freq_markers": "F",
        "keybinds/freq_endless_markers": "G",
        "keybinds/mag_markers": "M",
        "keybinds/mag_endless_markers": "N",

        # Keybinds — Analysis & Tool Modes
        "keybinds/filter_mode": "B",
        "keybinds/stats_mode": "S",
        "keybinds/overlay_mode": "O",
        "keybinds/plugins_mode": "P",

        # Keybinds — Marker Locks & Sub-Controls
        "keybinds/lock_m1": "1",
        "keybinds/lock_m2": "2",
        "keybinds/lock_delta": "D",
        "keybinds/lock_center": "C",
        "keybinds/stats_def": "Q",
        "keybinds/stats_res": "W",
        "keybinds/toggle_bpf": "[",
        "keybinds/toggle_bsf": "]",
        "keybinds/panel_action": "A",

        # Keybinds — Plot Mode Toolbar Buttons
        "keybinds/plot_mode_1": "F1",
        "keybinds/plot_mode_2": "F2",
        "keybinds/plot_mode_3": "F3",
        "keybinds/plot_mode_4": "F4",
        "keybinds/plot_mode_5": "F5",
        "keybinds/plot_mode_6": "F6",
        "keybinds/plot_mode_7": "F7",
        "keybinds/plot_mode_8": "F8",
        "keybinds/plot_mode_9": "F9",
        "keybinds/plot_mode_10": "F10"
    }

    def __init__(self):
        # Organization and Application names help define where QSettings saves (Registry on Windows)
        self.settings = QSettings("IQViewProject", "IQView")
        self._set_defaults()

    def _set_defaults(self):
        # Migrate legacy mag_markers="F" if freq_markers is being introduced for the first time
        if not self.settings.contains("keybinds/freq_markers"):
            if self.settings.value("keybinds/mag_markers") == "F":
                self.settings.setValue("keybinds/mag_markers", "M")

        # Migrate legacy light zoom_box_color="#ffffff" to "#000000"
        if self.settings.value("ui/light/zoom_box_color") in ("#ffffff", "#fff", "white", "#FFFFFF"):
            self.settings.setValue("ui/light/zoom_box_color", "#000000")

        # Migrate legacy undo_zoom="Z" to "Ctrl+Z"
        if self.settings.value("keybinds/undo_zoom") == "Z":
            self.settings.setValue("keybinds/undo_zoom", "Ctrl+Z")

        # One-time migration (v2): merge newly added default extensions (SigMF,
        # cf32/fc32/cfile, cs32/cs16/cs8/cu8, f32/f64, s16/s8/u8, etc.) into
        # existing user mappings without overwriting user customizations, and
        # normalize legacy 'int16' -> 'cs16' / '.mat' -> 'mat' / '.r3f' -> 'r3f'.
        try:
            ext_ver = int(self.settings.value("core/extension_mapping_version", 1))
        except (TypeError, ValueError):
            ext_ver = 1
        if ext_ver < 2:
            if self.settings.value("core/type") == "int16":
                self.settings.setValue("core/type", "cs16")
            if self.settings.contains("core/extension_mapping"):
                saved = self.settings.value("core/extension_mapping")
                if isinstance(saved, dict):
                    migrated = {}
                    for ext_k, val_t in saved.items():
                        ext_norm = str(ext_k).strip().lower()
                        if val_t == "int16":
                            val_t = "cs16"
                        elif ext_norm == ".mat" and val_t == "complex64":
                            val_t = "mat"
                        elif ext_norm == ".r3f" and val_t == "complex64":
                            val_t = "r3f"
                        migrated[ext_norm] = val_t
                    # Preserve factory ordering for newly added defaults, followed by any custom keys
                    merged = {}
                    for def_ext, def_type in self.DEFAULT_SETTINGS["core/extension_mapping"].items():
                        merged[def_ext] = migrated.get(def_ext, def_type)
                    for ext_k, val_t in migrated.items():
                        if ext_k not in merged:
                            merged[ext_k] = val_t
                    self.settings.setValue("core/extension_mapping", merged)
            self.settings.setValue("core/extension_mapping_version", 2)

        # Only set if they don't exist
        for key, value in self.DEFAULT_SETTINGS.items():
            if not self.settings.contains(key):
                self.settings.setValue(key, value)

    def get_default(self, key):
        """Returns the factory default for a given key."""
        return self.DEFAULT_SETTINGS.get(key)

    def get(self, key, default=None):
        val = self.settings.value(key, default)
        expected_list = isinstance(default, list) or isinstance(self.DEFAULT_SETTINGS.get(key), list)
        if expected_list:
            if val is None:
                if self.settings.contains(key):
                    return []
                return list(default) if isinstance(default, list) else list(self.DEFAULT_SETTINGS.get(key, []))
            if isinstance(val, str):
                return [] if val == "" else [val]
            if isinstance(val, (list, tuple)):
                return list(val)
            return [val]
        expected_bool = isinstance(default, bool) or isinstance(self.DEFAULT_SETTINGS.get(key), bool)
        if expected_bool and isinstance(val, str):
            if val.lower() == "true": return True
            if val.lower() == "false": return False
        return val

    def set(self, key, value):
        self.settings.setValue(key, value)
        self.settings.sync() # Ensure it's written to disk

    def all_settings(self):
        """Returns all settings as a nested dictionary with type coercion and collision safety."""
        data = {}
        for key in self.settings.allKeys():
            parts = key.split("/")
            curr = data
            for part in parts[:-1]:
                existing = curr.get(part)
                if not isinstance(existing, dict):
                    curr[part] = {"": existing} if part in curr else {}
                curr = curr[part]
            leaf = parts[-1]
            val = self.get(key)
            if isinstance(curr.get(leaf), dict):
                curr[leaf][""] = val
            else:
                curr[leaf] = val
        return data

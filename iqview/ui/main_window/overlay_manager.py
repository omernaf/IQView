"""iqview/ui/main_window/overlay_manager.py

OverlayManagerMixin — mixed into SpectrogramWindow.

Provides the full public overlay API (add_overlay, remove_overlay,
update_overlay, clear_overlays, get_overlays) and manages the matching
pyqtgraph graphics items on the spectrogram PlotItem.

LINE / HLINE overlays use pg.InfiniteLine so they integrate correctly with
the endless-marker system that already relies on those objects.
All other shapes (RECT, DOT) use OverlayItem.
"""

from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict, List, Optional, Tuple

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor

from ..overlay import Overlay, OverlayItem, OverlayShape, _BORDER_STYLE_MAP


class OverlayManagerMixin:
    """
    Manages overlays displayed on the spectrogram.

    Attributes added to the host class
    -----------------------------------
    overlays          : list[Overlay]
    _overlay_items    : dict[str, OverlayItem | pg.InfiniteLine]
    """

    # ------------------------------------------------------------------
    # Initialisation (call from SpectrogramWindow.__init__)
    # ------------------------------------------------------------------

    _MAX_UNDO_STACK = 200

    def _init_overlays(self) -> None:
        self.overlays: List[Overlay] = []
        self._overlay_items: Dict[str, Any] = {}   # id → OverlayItem | pg.InfiniteLine
        self.selected_overlay_id: Optional[str] = None
        if not hasattr(self, '_undo_stack'):
            self._undo_stack: List[Dict[str, Any]] = []

    def _push_undo_entry(self, entry: Dict[str, Any]) -> None:
        """Append an undo entry to the shared chronological Ctrl+Z stack."""
        if not hasattr(self, '_undo_stack') or self._undo_stack is None:
            self._undo_stack = []
        self._undo_stack.append(entry)
        if len(self._undo_stack) > self._MAX_UNDO_STACK:
            del self._undo_stack[:len(self._undo_stack) - self._MAX_UNDO_STACK]

    @staticmethod
    def _snapshot_overlay(overlay: Overlay) -> Dict[str, Any]:
        """Return a deep-copied, lightweight snapshot of *overlay* (excluding transient o.iq)."""
        snap = overlay.to_dict()
        try:
            snap["metadata"] = copy.deepcopy(overlay.metadata)
        except Exception:
            snap["metadata"] = dict(overlay.metadata) if isinstance(overlay.metadata, dict) else {}
        return snap

    def _restore_modified_overlay(self, overlay_id: str, before_snap: Dict[str, Any]) -> bool:
        """Restore *overlay_id* to the state captured in *before_snap*."""
        overlay = self._get_overlay_by_id(overlay_id)
        if overlay is None:
            return False
        restored = Overlay.from_dict(before_snap)
        try:
            restored_meta = copy.deepcopy(restored.metadata)
        except Exception:
            restored_meta = dict(restored.metadata) if isinstance(restored.metadata, dict) else {}
        self.update_overlay(
            overlay_id,
            _refresh_ui=True,
            _record_undo=False,
            shape=restored.shape,
            points=list(restored.points),
            center=restored.center,
            color=restored.color,
            alpha=restored.alpha,
            border_width=restored.border_width,
            border_color=restored.border_color,
            border_style=restored.border_style,
            display_str=restored.display_str,
            hover_str=restored.hover_str,
            tag_pos=restored.tag_pos,
            visible=restored.visible,
            locked=restored.locked,
            z_order=restored.z_order,
            source=restored.source,
            metadata=restored_meta,
        )
        return True

    def _restore_deleted_overlays(self, items: List[Tuple[int, Dict[str, Any]]]) -> int:
        """Re-insert deleted overlays in their original list order."""
        restored_count = 0
        for orig_idx, snap in sorted(items, key=lambda pair: pair[0]):
            ov = Overlay.from_dict(snap)
            try:
                ov.metadata = copy.deepcopy(ov.metadata)
            except Exception:
                pass
            if any(o.id == ov.id for o in self.overlays):
                continue
            insert_at = max(0, min(orig_idx, len(self.overlays)))
            self.overlays.insert(insert_at, ov)
            self._sync_overlay_item(ov, _sync_multi_row=False)
            restored_count += 1
        if restored_count > 0:
            self.refresh_overlays_ui()
        return restored_count

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add_overlay(self, overlay: Overlay, _refresh_ui: bool = True, _record_undo: bool = False) -> str:
        """
        Add an overlay to the spectrogram.  Returns the overlay's id.
        Safe to call before the plot is initialised (items are created lazily).
        """
        # Prevent duplicate ids
        if any(o.id == overlay.id for o in self.overlays):
            self._sync_overlay_item(overlay, _sync_multi_row=_refresh_ui)
            return overlay.id

        self.overlays.append(overlay)
        self._sync_overlay_item(overlay, _sync_multi_row=_refresh_ui)

        if _record_undo:
            self._push_undo_entry({
                "type": "overlay_add",
                "overlay_ids": [overlay.id],
            })

        if _refresh_ui:
            self.refresh_overlays_ui()
        return overlay.id

    def refresh_overlays_ui(self) -> None:
        """Refresh overlay list panel, plugin overlay pills, marker info, and multi-row view in one pass."""
        if hasattr(self, 'marker_panel'):
            eff_mode = getattr(self, 'interaction_mode', '')
            if eff_mode in ('ZOOM', 'MOVE'):
                eff_mode = getattr(self.marker_panel, 'last_marker_mode', '')
            if eff_mode == 'OVERLAY' and hasattr(self.marker_panel, 'update_overlay_list'):
                self.marker_panel.update_overlay_list(self.overlays)
            if hasattr(self.marker_panel, 'update_plugin_overlay_pills'):
                self.marker_panel.update_plugin_overlay_pills(self.overlays)
        if hasattr(self, 'update_marker_info'):
            self.update_marker_info()
        self.sync_multi_row_overlays()

    def toggle_source_overlays_visible(self, source: str) -> bool:
        """Toggle visibility of all overlays matching *source* and return the new visibility state."""
        matching = [o for o in self.overlays if o.source == source]
        if not matching:
            return True
        any_vis = any(o.visible for o in matching)
        new_vis = not any_vis
        for o in matching:
            o.visible = new_vis
            item = self._overlay_items.get(o.id)
            if item is not None:
                item.setVisible(new_vis)
        self.refresh_overlays_ui()
        return new_vis

    def select_overlay(self, overlay_id: Optional[str], scroll_to_row: bool = True) -> None:
        """
        Select an overlay by id (or pass None to clear selection).
        Highlights the overlay on the spectrogram, switches to the Overlay table
        if needed, and jumps/scrolls to its row in the Overlay table.
        """
        if overlay_id is not None and self._get_overlay_by_id(overlay_id) is None:
            overlay_id = None

        self.selected_overlay_id = overlay_id

        for oid, item in self._overlay_items.items():
            if isinstance(item, OverlayItem):
                new_sel = (oid == overlay_id)
                if getattr(item, '_selected', False) != new_sel:
                    item._selected = new_sel
                    item.update()

        if hasattr(self, 'marker_panel'):
            if overlay_id is not None and scroll_to_row:
                curr_mode = getattr(self, 'interaction_mode', 'TIME')
                if curr_mode in ('ZOOM', 'MOVE'):
                    self._prev_interaction_mode = 'OVERLAY'
                    self.marker_panel.last_marker_mode = 'OVERLAY'
                    self.marker_panel.update_headers(curr_mode)
                elif curr_mode != 'OVERLAY':
                    self.set_interaction_mode('OVERLAY')
                if hasattr(self.marker_panel, 'update_overlay_list'):
                    self.marker_panel.update_overlay_list(self.overlays)
            if hasattr(self.marker_panel, 'set_selected_overlay'):
                self.marker_panel.set_selected_overlay(overlay_id, scroll_to_row=scroll_to_row)

        self.sync_multi_row_overlays()

    # ------------------------------------------------------------------
    # Placement via click / drag (called from CustomViewBox)
    # ------------------------------------------------------------------

    def _active_view_range(self):
        """Return (xr, yr) from Multi-Row row 0 when Multi-Row mode is active, else 1-Row view."""
        if (
            hasattr(self, 'spectrogram_stack')
            and self.spectrogram_stack.currentIndex() == 1
            and hasattr(self, 'multi_row_view')
            and getattr(self.multi_row_view, 'rows', None)
        ):
            return self.multi_row_view.rows[0]['plot'].viewRange()
        return self.spectrogram_view.plot_item.viewRange()

    def place_overlay_by_click(self, view_pos) -> None:
        """
        Single-click in OVERLAY mode → place a default-sized shape centered at the click.
        """
        waterfall = self.spectrogram_view.is_waterfall
        # In standard mode: X=time, Y=freq. In waterfall: X=freq, Y=time.
        if waterfall:
            t = view_pos.y()
            f = view_pos.x()
        else:
            t = view_pos.x()
            f = view_pos.y()
        
        shape = OverlayShape.LINE
        if hasattr(self, 'marker_panel') and hasattr(self.marker_panel, 'cb_overlay_shape'):
            shape = self.marker_panel.cb_overlay_shape.currentData() or OverlayShape.LINE
            
        xr, yr = self._active_view_range()
        w = abs(xr[1] - xr[0]) * 0.1
        h = abs(yr[1] - yr[0]) * 0.1
        # Convert view-space w/h to logical time/freq extents
        if waterfall:
            t_span = h   # Y carries time
            f_span = w   # X carries freq
        else:
            t_span = w
            f_span = h
        
        points = []
        center = None
        alpha = 0.20
        
        if shape == OverlayShape.LINE:
            points = [(t, 0.0)]
            alpha = 0.0
        elif shape == OverlayShape.HLINE:
            points = [(0.0, f)]
            alpha = 0.0
        elif shape == OverlayShape.X_REGION:   # time band
            points = [(t - t_span/2, 0.0), (t + t_span/2, 0.0)]
        elif shape == OverlayShape.Y_REGION:   # freq band
            points = [(0.0, f - f_span/2), (0.0, f + f_span/2)]
        elif shape == OverlayShape.RECT:
            points = [(t - t_span/2, f - f_span/2), (t + t_span/2, f + f_span/2)]

        overlay = Overlay(
            shape=shape,
            points=points,
            center=center,
            color='#008800',
            alpha=alpha,
            border_width=2,
            border_style='solid',
            display_str='',
            hover_str='',
            z_order=8,
            source='user',
        )
        self.add_overlay(overlay, _record_undo=True)

    def place_overlay_by_drag(self, start_view, end_view) -> None:
        """
        Drag in OVERLAY mode → place a shape spanning the dragged region.
        start_view / end_view are QPointF in data/view coordinates.
        """
        waterfall = self.spectrogram_view.is_waterfall
        if waterfall:
            # X=freq, Y=time in view space
            t0, f0 = start_view.y(), start_view.x()
            t1, f1 = end_view.y(),   end_view.x()
        else:
            t0, f0 = start_view.x(), start_view.y()
            t1, f1 = end_view.x(),   end_view.y()

        # Require a minimum drag distance to avoid accidental placements
        xr, yr = self._active_view_range()
        min_w = abs(xr[1] - xr[0]) * 0.005
        min_h = abs(yr[1] - yr[0]) * 0.005
        # Use view-space drag for the threshold check
        if abs(end_view.x() - start_view.x()) < min_w and abs(end_view.y() - start_view.y()) < min_h:
            self.place_overlay_by_click(start_view)
            return

        shape = OverlayShape.RECT
        if hasattr(self, 'marker_panel') and hasattr(self.marker_panel, 'cb_overlay_shape'):
            shape = self.marker_panel.cb_overlay_shape.currentData() or OverlayShape.RECT
            
        points = []
        center = None
        alpha = 0.20
        
        if shape == OverlayShape.LINE:
            points = [(t0, 0.0)]
            alpha = 0.0
        elif shape == OverlayShape.HLINE:
            points = [(0.0, f0)]
            alpha = 0.0
        elif shape == OverlayShape.X_REGION:   # time band
            points = [(min(t0, t1), 0.0), (max(t0, t1), 0.0)]
        elif shape == OverlayShape.Y_REGION:   # freq band
            points = [(0.0, min(f0, f1)), (0.0, max(f0, f1))]
        elif shape == OverlayShape.RECT:
            points = [(min(t0, t1), min(f0, f1)), (max(t0, t1), max(f0, f1))]

        overlay = Overlay(
            shape=shape,
            points=points,
            center=center,
            color='#008800',
            alpha=alpha,
            border_width=2,
            border_style='solid',
            display_str='',
            hover_str='',
            z_order=8,
            source='user',
        )
        self.add_overlay(overlay, _record_undo=True)

    def remove_overlay(self, overlay_id: str, _refresh_ui: bool = True, _record_undo: bool = False) -> None:
        """Remove an overlay by id, cleaning up its graphics item."""
        overlay = self._get_overlay_by_id(overlay_id)
        if overlay is None:
            return

        if _record_undo:
            orig_idx = next((i for i, o in enumerate(self.overlays) if o.id == overlay_id), len(self.overlays))
            self._push_undo_entry({
                "type": "overlay_delete",
                "items": [(orig_idx, self._snapshot_overlay(overlay))],
            })

        if getattr(self, 'selected_overlay_id', None) == overlay_id:
            self.selected_overlay_id = None

        self._remove_graphics_item(overlay_id, overlay)

        self.overlays = [o for o in self.overlays if o.id != overlay_id]

        if _refresh_ui:
            self.refresh_overlays_ui()

    def update_overlay(self, overlay_id: str, _refresh_ui: bool = True, _record_undo: bool = False, **kwargs) -> None:
        """
        Partial update of an overlay's properties.
        Example: update_overlay(oid, color='#ff0000', display_str='New tag')
        """
        overlay = self._get_overlay_by_id(overlay_id)
        if overlay is None:
            return

        before_snap = self._snapshot_overlay(overlay) if _record_undo else None

        geom_changed = any(
            k in kwargs and getattr(overlay, k, None) != kwargs[k]
            for k in ("points", "center", "shape")
        )

        for key, value in kwargs.items():
            if hasattr(overlay, key):
                setattr(overlay, key, value)

        if geom_changed and "iq" not in kwargs:
            overlay.iq = None
            overlay.fs = None

        if _record_undo and before_snap is not None:
            after_snap = self._snapshot_overlay(overlay)
            if after_snap != before_snap:
                self._push_undo_entry({
                    "type": "overlay_modify",
                    "overlay_id": overlay_id,
                    "before": before_snap,
                })

        # Re-sync the graphics item (may re-create if shape changed)
        self._sync_overlay_item(overlay, _sync_multi_row=_refresh_ui)

        if _refresh_ui:
            self.refresh_overlays_ui()

    def clear_overlays(self, source: Optional[str] = None, _record_undo: bool = False) -> None:
        """
        Remove overlays matching source ('user', a mod name, …).
        Pass source=None to clear ALL overlays regardless of source.
        """
        matching = [
            (idx, o) for idx, o in enumerate(self.overlays)
            if source is None or o.source == source
        ]
        if _record_undo and matching:
            self._push_undo_entry({
                "type": "overlay_delete",
                "items": [(idx, self._snapshot_overlay(o)) for idx, o in matching],
            })

        to_remove = [o.id for _, o in matching]
        if getattr(self, 'selected_overlay_id', None) in to_remove:
            self.selected_overlay_id = None
        for oid in to_remove:
            overlay = self._get_overlay_by_id(oid)
            if overlay:
                self._remove_graphics_item(oid, overlay)
        self.overlays = [o for o in self.overlays
                         if source is not None and o.source != source]

        self.refresh_overlays_ui()

    def get_overlays(self, source: Optional[str] = None) -> List[Overlay]:
        """Return overlays filtered by source, or all if source is None."""
        if source is None:
            return list(self.overlays)
        return [o for o in self.overlays if o.source == source]

    def _get_overlay_by_id(self, overlay_id: str) -> Optional[Overlay]:
        for o in self.overlays:
            if o.id == overlay_id:
                return o
        return None

    # ------------------------------------------------------------------
    # Graphics synchronisation
    # ------------------------------------------------------------------

    def _sync_overlay_item(self, overlay: Overlay, _sync_multi_row: bool = True) -> None:
        """
        Create or recreate the graphics item for *overlay*.
        Removes any existing item first so changes to shape/geometry are reflected.
        """
        # Preserve endless-marker list membership & position across item recreation
        old_item = self._overlay_items.get(overlay.id)
        endless_list_attr = None
        endless_idx = None
        if old_item is not None:
            for attr in ('markers_time_endless', 'markers_freq_endless'):
                lst = getattr(self, attr, None)
                if isinstance(lst, list) and old_item in lst:
                    endless_list_attr = attr
                    endless_idx = lst.index(old_item)
                    break

        # Remove existing item if present
        if overlay.id in self._overlay_items:
            self._remove_graphics_item(overlay.id, overlay)

        if not hasattr(self, 'spectrogram_view'):
            return  # Not yet initialised

        plot_item = self.spectrogram_view.plot_item

        if overlay.shape in (OverlayShape.LINE, OverlayShape.HLINE):
            item = self._create_line_item(overlay)
            if item is None:
                return
            item.setZValue(overlay.z_order)
            item.setVisible(overlay.visible)
            plot_item.addItem(item, ignoreBounds=True)
            self._overlay_items[overlay.id] = item
            if endless_list_attr is not None:
                target_attr = 'markers_time_endless' if overlay.shape == OverlayShape.LINE else 'markers_freq_endless'
                target_lst = getattr(self, target_attr, None)
                if isinstance(target_lst, list) and item not in target_lst:
                    if target_attr == endless_list_attr and endless_idx is not None:
                        target_lst.insert(min(endless_idx, len(target_lst)), item)
                    else:
                        target_lst.append(item)
        elif overlay.shape in (OverlayShape.X_REGION, OverlayShape.Y_REGION):
            item = self._create_region_item(overlay)
            if item is None:
                return
            item.setZValue(overlay.z_order)
            item.setVisible(overlay.visible)
            plot_item.addItem(item, ignoreBounds=True)
            self._overlay_items[overlay.id] = item
        else:
            waterfall = getattr(self.spectrogram_view, 'is_waterfall', False)
            item = OverlayItem(
                overlay,
                waterfall=waterfall,
                on_geometry_changed=self._persist_overlay_drag,
                on_selected=self.select_overlay,
                on_double_clicked=self._on_overlay_item_double_clicked,
            )
            item._selected = (overlay.id == getattr(self, 'selected_overlay_id', None))
            item.setZValue(overlay.z_order)
            item.setVisible(overlay.visible)
            plot_item.addItem(item, ignoreBounds=True)
            item.attach_to_plot(plot_item)
            self._overlay_items[overlay.id] = item

        if _sync_multi_row:
            self.sync_multi_row_overlays()

    def _on_overlay_item_double_clicked(self, oid: str) -> None:
        self.select_overlay(oid, scroll_to_row=True)
        self.inspect_overlay(oid)

    def _create_line_item(self, overlay: Overlay) -> Optional[pg.InfiniteLine]:
        """Build a pg.InfiniteLine for a LINE or HLINE overlay.

        LINE  = time marker (vertical in standard, horizontal in waterfall)
        HLINE = freq marker (horizontal in standard, vertical in waterfall)
        """
        if not overlay.points:
            return None

        waterfall = self.spectrogram_view.is_waterfall
        is_time = (overlay.shape == OverlayShape.LINE)

        # Standard: time=90°, freq=0°  |  Waterfall: time=0°, freq=90°
        if waterfall:
            angle = 0 if is_time else 90
        else:
            angle = 90 if is_time else 0

        pos = overlay.points[0][0] if is_time else overlay.points[0][1]
        movable = False

        bc = overlay.border_color or overlay.color
        pen = pg.mkPen(
            bc,
            width=overlay.border_width,
            style=_BORDER_STYLE_MAP.get(overlay.border_style, Qt.PenStyle.SolidLine),
        )
        hover_pen = pg.mkPen(bc, width=overlay.border_width + 1)

        label_opts = {
            'position': 0.1,
            'color': '#f5f7fa',
            'fill': pg.mkBrush(18, 18, 22, 200),
            'anchors': [(0, 0), (0, 0)],
        }
        line = pg.InfiniteLine(
            pos=pos,
            angle=angle,
            movable=movable,
            pen=pen,
            hoverPen=hover_pen,
            label=overlay.display_str or None,
            labelOpts=label_opts if overlay.display_str else {},
        )
        tip = overlay.get_truncated_hover()
        if tip:
            line.setToolTip(tip)

        return line

    def _create_region_item(self, overlay: Overlay):
        """Build a pg.LinearRegionItem for an X_REGION or Y_REGION overlay.

        X_REGION = time band (vertical stripe in standard, horizontal in waterfall)
        Y_REGION = freq band (horizontal stripe in standard, vertical in waterfall)
        """
        if not overlay.points or len(overlay.points) < 2:
            return None

        waterfall = self.spectrogram_view.is_waterfall
        is_time_band = (overlay.shape == OverlayShape.X_REGION)

        # Standard: time band = vertical strip (orientation='vertical')
        #           freq band = horizontal strip (orientation='horizontal')
        # Waterfall: axes swap, so orientations invert
        if waterfall:
            orientation = 'horizontal' if is_time_band else 'vertical'
        else:
            orientation = 'vertical' if is_time_band else 'horizontal'

        if is_time_band:
            v0 = overlay.points[0][0]   # t_start
            v1 = overlay.points[1][0]   # t_end
        else:
            v0 = overlay.points[0][1]   # f_start
            v1 = overlay.points[1][1]   # f_end

        bc = QColor(overlay.border_color or overlay.color)
        fc = QColor(overlay.color)
        fc.setAlphaF(max(0.0, min(1.0, overlay.alpha)))

        pen = pg.mkPen(
            bc,
            width=overlay.border_width,
            style=_BORDER_STYLE_MAP.get(overlay.border_style, Qt.PenStyle.SolidLine),
        )
        brush = pg.mkBrush(fc)

        # Always keep LinearRegionItem movable=False (InfiniteLine rule) so it never
        # intercepts Ctrl-zoom, Space-pan, or marker clicks inside the band.
        region = pg.LinearRegionItem(
            values=[min(v0, v1), max(v0, v1)],
            orientation=orientation,
            brush=brush,
            pen=pen,
            movable=False,
        )
        tip = overlay.get_truncated_hover()
        if tip:
            region.setToolTip(tip)

        return region

    def _persist_overlay_drag(self, overlay_id: str, _before_geom: Optional[Dict[str, Any]] = None, **kwargs) -> None:
        """
        Called when an interactive drag/resize finishes on an OverlayItem or
        InfiniteLine.  Geometry is already mutated in-place; this just refreshes
        the panel without recreating graphics.
        """
        overlay = self._get_overlay_by_id(overlay_id)
        if overlay is None:
            return
        # Synchronise any kwargs that differ (safety guard)
        for key, value in kwargs.items():
            if hasattr(overlay, key):
                setattr(overlay, key, value)

        geom_actually_changed = True
        if isinstance(_before_geom, dict):
            prev_pts = [tuple(p) for p in _before_geom.get("points", [])]
            prev_center = _before_geom.get("center")
            cur_pts = [tuple(p) for p in overlay.points]
            cur_center = tuple(overlay.center) if overlay.center else None
            geom_actually_changed = (cur_pts != prev_pts) or (cur_center != prev_center)
            if geom_actually_changed:
                before_snap = self._snapshot_overlay(overlay)
                before_snap["points"] = [list(p) for p in prev_pts]
                before_snap["center"] = list(prev_center) if prev_center else None
                self._push_undo_entry({
                    "type": "overlay_modify",
                    "overlay_id": overlay_id,
                    "before": before_snap,
                })

        # Geometry was moved/resized interactively — invalidate stale cached baseband IQ
        if geom_actually_changed and "iq" not in kwargs:
            overlay.iq = None
            overlay.fs = None
        # Refresh label position on OverlayItem without recreating it
        item = self._overlay_items.get(overlay_id)
        if isinstance(item, OverlayItem):
            item.prepareGeometryChange()
            item._update_label_pos()
            item.update()
        if hasattr(self, 'marker_panel') and self.interaction_mode == 'OVERLAY':
            if hasattr(self.marker_panel, 'update_overlay_list'):
                self.marker_panel.update_overlay_list(self.overlays)
        self.sync_multi_row_overlays()

    def _remove_graphics_item(self, overlay_id: str, overlay: Overlay) -> None:
        """Remove the graphics item from the scene and clean up side effects."""
        item = self._overlay_items.pop(overlay_id, None)
        if item is None:
            return

        if not hasattr(self, 'spectrogram_view'):
            return

        plot_item = self.spectrogram_view.plot_item

        if isinstance(item, OverlayItem):
            item.detach_from_plot()
            try:
                plot_item.removeItem(item)
            except Exception:
                pass
        else:
            # pg.InfiniteLine — may also live in the endless-marker lists
            try:
                plot_item.removeItem(item)
            except Exception:
                pass
            # Keep endless-marker lists consistent
            if overlay.shape == OverlayShape.LINE:
                if item in getattr(self, 'markers_time_endless', []):
                    self.markers_time_endless.remove(item)
            elif overlay.shape == OverlayShape.HLINE:
                if item in getattr(self, 'markers_freq_endless', []):
                    self.markers_freq_endless.remove(item)

    def refresh_overlays_theme(self) -> None:
        """
        Called when the theme changes.  Re-syncs all overlay items.

        User-defined colours are intentionally NOT overridden here — only
        line overlays that used the auto-theme colour on creation need updating.
        """
        for overlay in list(self.overlays):
            self._sync_overlay_item(overlay, _sync_multi_row=False)
        self.sync_multi_row_overlays()

    # ------------------------------------------------------------------
    # Export / Import & Promotion
    # ------------------------------------------------------------------

    def export_overlays(self) -> None:
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        import datetime

        exportable = list(self.overlays)
        if not exportable:
            QMessageBox.information(self, "Export Overlays", "No overlays to export.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self, "Export Overlays", "", "JSON Files (*.json)"
        )
        if not path:
            return

        # ── Build optional metadata block ────────────────────────────────────
        meta: dict = {
            "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        fp = getattr(self, 'file_path', None)
        if fp:
            meta["file_name"] = os.path.basename(fp)
            meta["file_path"] = fp
        rate = getattr(self, 'rate', None)
        if rate is not None:
            meta["sample_rate_hz"] = float(rate)
        fc = getattr(self, 'fc', None)
        if fc is not None:
            meta["center_freq_hz"] = float(fc)
        fft = getattr(self, 'fft_size', None)
        if fft is not None:
            meta["fft_size"] = int(fft)
        wt = getattr(self, 'window_type', None)
        if wt is not None:
            meta["window_type"] = str(wt)
        overlap = getattr(self, 'overlap_percent', None)
        if overlap is not None:
            meta["overlap_percent"] = float(overlap)
        dtype = getattr(self, 'data_type', None)
        if dtype is not None:
            meta["data_type"] = getattr(dtype, '__name__', str(dtype))
        is_complex = getattr(self, 'is_complex', None)
        if is_complex is not None:
            meta["is_complex"] = bool(is_complex)

        data = {
            "version": 1,
            "metadata": meta,
            "overlays": [o.to_dict() for o in exportable],
        }
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
            QMessageBox.information(self, "Export Successful", f"Saved {len(exportable)} overlays to {path}.")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Failed to export overlays:\n{exc}")

    def promote_plugin_overlays(self, source: Optional[str] = None) -> int:
        """
        Convert plugin-created overlays into 'user' overlays so they are
        preserved when plugin overlays are cleared or re-run.
        """
        promoted = 0
        for o in self.overlays:
            if o.source != 'user' and (source is None or o.source == source):
                o.metadata.setdefault("original_source", o.source)
                o.source = 'user'
                promoted += 1
        if promoted > 0:
            self.refresh_overlays_ui()
            if hasattr(self, 'statusBar'):
                self.statusBar().showMessage(
                    f"Promoted {promoted} plugin overlay(s) to user overlays.", 3500
                )
        return promoted

    def import_overlays(self, path: Optional[str] = None) -> None:
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        
        if not isinstance(path, str) or not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "Import Overlays", "", "Overlay Files (*.json *.overlays);;All Files (*)"
            )
        if not path:
            return

        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception as exc:
            QMessageBox.critical(self, "Import Failed", f"Failed to read overlay file:\n{exc}")
            return

        if not isinstance(data, dict) or not isinstance(data.get("overlays"), list):
            QMessageBox.critical(
                self, "Import Failed",
                "Overlay file has an invalid format (expected a JSON object containing an 'overlays' list)."
            )
            return

        imported_count = 0
        for d in data["overlays"]:
            if not isinstance(d, dict):
                continue
            try:
                import uuid
                o = Overlay.from_dict(d)
                o.source = d.get("source", "user") or "user"
                o.id = str(uuid.uuid4())
                self.add_overlay(o, _refresh_ui=False)
                imported_count += 1
            except Exception as exc:
                print(f"[IQView] Skipping malformed overlay entry during import: {exc}")

        self.refresh_overlays_ui()
        QMessageBox.information(self, "Import Successful", f"Imported {imported_count} overlays.")

    # ------------------------------------------------------------------
    # Hit-Testing, Overlay Inspector & Native Tab Analysis
    # ------------------------------------------------------------------

    def find_overlays_at_view_pos(self, view_pos, view_box=None) -> List[Overlay]:
        """
        Return all visible overlays containing *view_pos* (in ViewBox coordinates),
        sorted from most specific (highest z_order / smallest area) to least.
        """
        waterfall = getattr(getattr(self, 'spectrogram_view', None), 'is_waterfall', False)
        if waterfall:
            t = float(view_pos.y())
            f = float(view_pos.x())
        else:
            t = float(view_pos.x())
            f = float(view_pos.y())

        # Compute line hit tolerances (~1.2% of visible span)
        t_tol, f_tol = 1e-3, 1e3
        vb = view_box or getattr(getattr(self, 'spectrogram_view', None), 'view_box', None)
        if vb is not None:
            try:
                xr, yr = vb.viewRange()
                if waterfall:
                    f_tol = abs(xr[1] - xr[0]) * 0.012
                    t_tol = abs(yr[1] - yr[0]) * 0.012
                else:
                    t_tol = abs(xr[1] - xr[0]) * 0.012
                    f_tol = abs(yr[1] - yr[0]) * 0.012
            except Exception:
                pass

        hits: List[ tuple[int, float, Overlay] ] = []

        for o in self.overlays:
            if not getattr(o, 'visible', True):
                continue
            matched = False
            area = float('inf')

            if o.shape == OverlayShape.RECT:
                if o.t_start <= t <= o.t_end and o.f_start <= f <= o.f_end:
                    matched = True
                    area = max(1e-18, o.duration * o.bandwidth)
            elif o.shape == OverlayShape.X_REGION:
                if o.t_start <= t <= o.t_end:
                    matched = True
                    area = o.duration * float(getattr(self, 'rate', 1e6))
            elif o.shape == OverlayShape.Y_REGION:
                if o.f_start <= f <= o.f_end:
                    matched = True
                    area = float(getattr(self, 'time_duration', 1.0)) * o.bandwidth
            elif o.shape == OverlayShape.LINE:
                if abs(t - o.t_start) <= t_tol:
                    matched = True
                    area = 0.0
            elif o.shape == OverlayShape.HLINE:
                if abs(f - o.f_start) <= f_tol:
                    matched = True
                    area = 0.0
            elif o.shape == OverlayShape.DOT:
                if abs(t - o.t_start) <= t_tol and abs(f - o.f_start) <= f_tol:
                    matched = True
                    area = 0.0

            if matched:
                hits.append((-int(getattr(o, 'z_order', 8)), area, o))

        hits.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in hits]

    def inspect_overlay(self, overlay_or_id) -> None:
        """Open the visual OverlayInspectorDialog for the given Overlay or overlay id."""
        overlay = (
            overlay_or_id
            if isinstance(overlay_or_id, Overlay)
            else self._get_overlay_by_id(str(overlay_or_id))
        )
        if overlay is None:
            return
        from ..overlay_inspector import OverlayInspectorDialog
        dlg = OverlayInspectorDialog(overlay, parent_window=self, parent=self)
        dlg.exec()

    def _get_overlay_display_name(self, overlay: Overlay) -> str:
        """Return the overlay's display_str if non-empty, or a fallback like 'Overlay #1'."""
        if overlay.display_str and overlay.display_str.strip():
            return overlay.display_str.strip()
        for i, o in enumerate(getattr(self, "overlays", [])):
            if o.id == overlay.id:
                return f"Overlay #{i + 1}"
        sh = overlay._shape_name().title() if hasattr(overlay, "_shape_name") else "Overlay"
        return f"{sh} ({overlay.id[:6]})"

    def analyze_overlay_in_tab(self, overlay_or_id, tab_type: str = "time") -> None:
        """
        Extract the narrowband DDC'd IQ for *overlay_or_id* via `o.get_samples()`
        (down-converting `f_center` to `0 Hz` baseband, filtering to `bandwidth`,
        and resampling to `bandwidth`) and open it in a named tab
        `'<Overlay Name> - <Popup Type>'`.
        """
        from PyQt6.QtWidgets import QMessageBox
        from iqview.plugins.context import PluginContext

        overlay = (
            overlay_or_id
            if isinstance(overlay_or_id, Overlay)
            else self._get_overlay_by_id(str(overlay_or_id))
        )
        if overlay is None:
            return

        has_cached_iq = getattr(overlay, "iq", None) is not None and len(overlay.iq) > 0
        if not has_cached_iq and overlay.duration <= 0:
            QMessageBox.information(
                self, "Analyze Overlay",
                "This overlay does not span a non-zero time duration."
            )
            return

        if not has_cached_iq and hasattr(self, "_confirm_large_segment"):
            if not self._confirm_large_segment(overlay.t_start, overlay.t_end, tab_type.title()):
                return

        ctx = PluginContext(
            sample_rate=float(getattr(self, 'rate', 1.0) or 1.0),
            center_freq=float(getattr(self, 'fc', 0.0) or 0.0),
            t_start=overlay.t_start,
            t_end=overlay.t_end,
            f_start=overlay.f_start,
            f_end=overlay.f_end,
            extract_iq_cb=lambda t0, t1: self.extract_iq_segment(t0, t1),
        )

        seg, seg_fs = overlay.get_samples(samples=None, info=ctx)
        if seg is None or len(seg) == 0:
            QMessageBox.warning(
                self, "Analyze Overlay",
                "Could not extract IQ samples for this overlay's time bounds."
            )
            return

        overlay_name = self._get_overlay_display_name(overlay)
        mode = tab_type.lower()
        view = None
        type_label = "Time Domain"

        if mode == "time":
            from ..time_domain.view import TimeDomainView
            type_label = "Time Domain"
            view = TimeDomainView(seg, overlay.t_start, seg_fs, parent_window=self)
        elif mode == "freq":
            from ..frequency_domain.view import FrequencyDomainView
            type_label = "Freq Domain"
            fc_tab = 0.0 if overlay.bandwidth > 0 else getattr(self, 'fc', 0.0)
            view = FrequencyDomainView(seg, fc_tab, seg_fs, parent_window=self)
        elif mode == "eye":
            from ..eye_diagram_dialog import EyeDiagramView
            type_label = "Eye Diagram"
            view = EyeDiagramView(seg, seg_fs, parent_window=self)
        elif mode in ("constellation", "scatter"):
            from ..constellation_dialog import ConstellationView
            type_label = "Scatter Plot"
            view = ConstellationView(seg, seg_fs, parent_window=self)

        if view is not None:
            tab_title = f"{overlay_name} - {type_label}"
            view._custom_tab_title = tab_title
            self.tabs.addTab(view, tab_title)
            self.tabs.setCurrentWidget(view)
            self.update_tab_names()

    def open_overlay_in_orbit(self, overlay_or_id) -> bool:
        """
        Open the demodulated ``metadata['bits']`` of *overlay_or_id* in OrBit
        via its single-instance CLI/JSON bridge.
        """
        from PyQt6.QtWidgets import QMessageBox
        from iqview.utils.orbit_bridge import OrbitNotFoundError, open_overlays_in_orbit

        overlay = (
            overlay_or_id
            if isinstance(overlay_or_id, Overlay)
            else self._get_overlay_by_id(str(overlay_or_id))
        )
        if overlay is None:
            return False

        ds_name = self._get_overlay_display_name(overlay)
        src_file = getattr(self, "file_path", None)
        if not isinstance(src_file, str):
            src_file = None

        try:
            open_overlays_in_orbit(
                [overlay],
                dataset_name=ds_name,
                combine_segments=True,
                include_rf_properties=True,
                source_file=src_file,
            )
            return True
        except OrbitNotFoundError as exc:
            QMessageBox.warning(self, "Open in OrBit", str(exc))
            return False
        except ValueError as exc:
            QMessageBox.information(self, "Open in OrBit", str(exc))
            return False
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Open in OrBit",
                f"Failed to launch OrBit:\n\n{exc}",
            )
            return False

    def sync_multi_row_overlays(self) -> None:
        if hasattr(self, 'multi_row_view') and hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            self.multi_row_view.sync_overlays(self.overlays, self.spectrogram_view.is_waterfall)



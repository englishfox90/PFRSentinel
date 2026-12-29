#!/usr/bin/env python3
"""
ML Prediction Review Tab

Shows all samples with ML predictions for validation review.
Compares ML predictions vs NINA roof state vs manual labels.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QLabel, QPushButton, QGroupBox, QHeaderView, QAbstractItemView,
    QComboBox, QProgressBar, QMessageBox, QApplication
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QBrush

from .calibration_store import load_calibration
from .jev_review import (
    JEV_KEY, conflict_kinds, is_corroborated, jev_block, review_priority,
)
from .label_suggestion import to_bool  # noqa: F401  re-exported for existing callers
from .worker_lifetime import join_worker, stop_worker

JEV_FILTERS = {
    9: "Jev disagrees with manual label (roof)",
    10: "Jev disagrees with manual label (sky)",
    11: "Jev + NINA/AI all against manual label",
    12: "Has Jev audit",
    13: "Missing Jev audit",
}


class ReviewTab(QWidget):
    """Tab for reviewing ML predictions vs ground truth."""
    
    # Signal to navigate to a specific sample in the labeling tab
    navigate_to_sample = Signal(int)

    FOLDER_COLUMN = 13

    def __init__(self, samples: list, parent=None):
        super().__init__(parent)
        self.samples = samples
        self.all_data = []
        self.filtered_data = []
        self._dirty = True   # loaded on first show, not at startup
        self._batch_worker = None

        self.setup_ui()

    def mark_dirty(self):
        """A calibration JSON changed; reload next time the tab is shown."""
        self._dirty = True

    def refresh_if_needed(self):
        if self._dirty:
            self.refresh_data()
    
    def setup_ui(self):
        """Setup the review UI."""
        layout = QVBoxLayout(self)
        
        # Stats summary
        stats_group = QGroupBox("Prediction Statistics")
        stats_layout = QHBoxLayout(stats_group)
        
        self.total_label = QLabel("Total: 0")
        self.total_label.setStyleSheet("font-size: 14px;")
        stats_layout.addWidget(self.total_label)
        
        self.with_ml_label = QLabel("With ML: 0")
        self.with_ml_label.setStyleSheet("font-size: 14px; color: #8b5cf6;")
        stats_layout.addWidget(self.with_ml_label)
        
        self.accuracy_label = QLabel("Accuracy vs NINA: --")
        self.accuracy_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #10b981;")
        stats_layout.addWidget(self.accuracy_label)
        
        self.accuracy_bar = QProgressBar()
        self.accuracy_bar.setRange(0, 100)
        self.accuracy_bar.setMaximumWidth(150)
        self.accuracy_bar.setStyleSheet("""
            QProgressBar { border: 1px solid #444; border-radius: 5px; text-align: center; }
            QProgressBar::chunk { background: #10b981; border-radius: 4px; }
        """)
        stats_layout.addWidget(self.accuracy_bar)

        self.ai_accuracy_label = QLabel("AI vs NINA: --")
        self.ai_accuracy_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #0EA5E9;")
        stats_layout.addWidget(self.ai_accuracy_label)

        stats_layout.addStretch()
        
        # Filter
        stats_layout.addWidget(QLabel("Filter:"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems([
            "All with ML predictions",
            "ML matches NINA",
            "ML disagrees with NINA",
            "Labeled samples only",
            "Unlabeled only",
            "Has AI suggestion",
            "Missing AI suggestion",
            "AI disagrees with NINA",
            "AI disagrees with manual label",
            *JEV_FILTERS.values(),
        ])
        self.filter_combo.currentIndexChanged.connect(self.apply_filter)
        stats_layout.addWidget(self.filter_combo)

        self.refresh_btn = QPushButton("🔄 Refresh")
        self.refresh_btn.clicked.connect(self.refresh_data)
        stats_layout.addWidget(self.refresh_btn)

        self.ai_run_btn = QPushButton("🌐 Run AI on filtered")
        self.ai_run_btn.setStyleSheet("background: #0EA5E9; color: white; font-weight: bold;")
        self.ai_run_btn.setToolTip("Send every filtered frame that has a lum image to the AI labeler")
        self.ai_run_btn.clicked.connect(self.run_ai_on_filtered)
        stats_layout.addWidget(self.ai_run_btn)

        self.ai_progress = QProgressBar()
        self.ai_progress.setRange(0, 100)
        self.ai_progress.setMaximumWidth(160)
        self.ai_progress.setVisible(False)
        stats_layout.addWidget(self.ai_progress)

        layout.addWidget(stats_group)
        
        # Results table
        self.table = QTableWidget()
        self.table.setColumnCount(15)
        self.table.setHorizontalHeaderLabels([
            "Timestamp", "ML Prediction", "Confidence", "NINA State",
            "ML vs NINA", "Manual Label", "ML vs Label",
            "AI Pred", "AI vs NINA", "AI vs Label",
            "Jev Roof", "Jev Sky", "Jev vs Label", "Folder", "Open"
        ])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self._on_row_activated)
        
        # Table styling
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setStyleSheet("""
            QTableWidget { 
                gridline-color: #333; 
                alternate-background-color: #252525;
            }
            QTableWidget::item { padding: 5px; }
            QHeaderView::section { 
                background: #333; 
                padding: 8px;
                border: 1px solid #444;
                font-weight: bold;
            }
        """)
        
        # Column sizing
        # Never ResizeToContents here: while the table is on screen Qt re-measures
        # the whole column on every setItem, which turned a 2,000-row fill into
        # minutes of frozen GUI. Columns are sized once, after the fill.
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(self.FOLDER_COLUMN, QHeaderView.Stretch)
        
        layout.addWidget(self.table)
        
        # Legend
        legend = QLabel(
            "🟢 OPEN  🔴 CLOSED  ✅ Match  ❌ Mismatch  ‼️ Mismatch, NINA/AI side with Jev  "
            "⚠️ No NINA data  📝 Labeled  ⬜ Unlabeled   ·   double-click a row to open it"
        )
        legend.setStyleSheet("color: #888; padding: 5px;")
        layout.addWidget(legend)
    
    def refresh_data(self):
        """Reload all sample data and refresh table."""
        self.all_data = []
        
        for idx, sample in enumerate(self.samples):
            if 'calibration' not in sample:
                continue
            
            try:
                cal = load_calibration(sample['calibration'])
            except (OSError, ValueError):
                continue
            
            ml = cal.get('ml_prediction')
            roof = cal.get('roof_state', {})
            labels = cal.get('labels', {})
            ai = cal.get('ai_suggestion')

            self.all_data.append({
                'index': idx,
                'timestamp': sample['timestamp'],
                'folder': str(sample['folder'].name),
                'ml_prediction': ml,
                'nina_state': roof,
                'labels': labels,
                'ai': ai,
                # Only what jev_review reads, so a row never pins the whole JSON.
                'jev_view': {'labels': labels, 'roof_state': roof,
                             'ai_suggestion': ai, JEV_KEY: jev_block(cal)},
                'lum': sample.get('lum'),
                'cal_path': sample['calibration'],
            })

        self._dirty = False
        self.apply_filter()
    
    def apply_filter(self):
        """Apply selected filter and update table."""
        filter_idx = self.filter_combo.currentIndex()
        
        self.filtered_data = []
        
        for item in self.all_data:
            ml = item['ml_prediction']
            nina = item['nina_state']
            labels = item['labels']
            ai = item['ai']
            has_label = bool(labels.get('labeled_at'))

            if filter_idx == 0:  # All with ML
                if ml:
                    self.filtered_data.append(item)
            elif filter_idx == 1:  # ML matches NINA
                if ml and nina.get('available'):
                    if to_bool(ml.get('roof_open')) == to_bool(nina.get('roof_open')):
                        self.filtered_data.append(item)
            elif filter_idx == 2:  # ML disagrees with NINA
                if ml and nina.get('available'):
                    if to_bool(ml.get('roof_open')) != to_bool(nina.get('roof_open')):
                        self.filtered_data.append(item)
            elif filter_idx == 3:  # Labeled only
                if has_label and ml:
                    self.filtered_data.append(item)
            elif filter_idx == 4:  # Unlabeled only
                if not has_label and ml:
                    self.filtered_data.append(item)
            elif filter_idx == 5:  # Has AI suggestion
                if ai:
                    self.filtered_data.append(item)
            elif filter_idx == 6:  # Missing AI suggestion
                if not ai:
                    self.filtered_data.append(item)
            elif filter_idx == 7:  # AI disagrees with NINA
                if ai and nina.get('available'):
                    if bool(ai.get('roof_open')) != to_bool(nina.get('roof_open')):
                        self.filtered_data.append(item)
            elif filter_idx == 8:  # AI disagrees with manual label
                if ai and has_label:
                    if bool(ai.get('roof_open')) != to_bool(labels.get('roof_open')):
                        self.filtered_data.append(item)
            elif filter_idx in JEV_FILTERS:
                if self._jev_filter_matches(filter_idx, item['jev_view']):
                    self.filtered_data.append(item)

        if filter_idx in JEV_FILTERS:
            # Corroborated conflicts first, then Jev's most confident disagreements.
            self.filtered_data.sort(key=lambda d: -review_priority(d['jev_view']))

        self.update_table()
        self.update_stats()
    
    @staticmethod
    def _jev_filter_matches(filter_idx: int, view: dict) -> bool:
        kinds = conflict_kinds(view)
        if filter_idx == 9:
            return "roof" in kinds
        if filter_idx == 10:
            return "sky" in kinds
        if filter_idx == 11:
            return is_corroborated(view)
        if filter_idx == 12:
            return jev_block(view) is not None
        return jev_block(view) is None

    def update_stats(self):
        """Update statistics labels."""
        total = len(self.all_data)
        with_ml = sum(1 for d in self.all_data if d['ml_prediction'])
        
        self.total_label.setText(f"Total: {total}")
        self.with_ml_label.setText(f"With ML: {with_ml}")
        
        # Calculate accuracy vs NINA
        correct = 0
        compared = 0
        for item in self.all_data:
            ml = item['ml_prediction']
            nina = item['nina_state']
            if ml and nina.get('available'):
                compared += 1
                if to_bool(ml.get('roof_open')) == to_bool(nina.get('roof_open')):
                    correct += 1
        
        if compared > 0:
            accuracy = (correct / compared) * 100
            self.accuracy_label.setText(f"Accuracy vs NINA: {accuracy:.1f}% ({correct}/{compared})")
            self.accuracy_bar.setValue(int(accuracy))
        else:
            self.accuracy_label.setText("Accuracy vs NINA: -- (no comparisons)")
            self.accuracy_bar.setValue(0)

        ai_correct = ai_compared = 0
        for item in self.all_data:
            ai = item['ai']
            nina = item['nina_state']
            if ai and nina.get('available'):
                ai_compared += 1
                if bool(ai.get('roof_open')) == to_bool(nina.get('roof_open')):
                    ai_correct += 1
        if ai_compared:
            self.ai_accuracy_label.setText(
                f"AI vs NINA: {ai_correct / ai_compared * 100:.1f}% ({ai_correct}/{ai_compared})")
        else:
            self.ai_accuracy_label.setText("AI vs NINA: --")
    
    def update_table(self):
        """Update table with filtered data."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.table.setUpdatesEnabled(False)
        try:
            self._fill_table()
            self.table.resizeColumnsToContents()
        finally:
            self.table.setUpdatesEnabled(True)
            QApplication.restoreOverrideCursor()

    def _fill_table(self):
        self.table.setRowCount(len(self.filtered_data))

        for row, item in enumerate(self.filtered_data):
            ml = item['ml_prediction']
            nina = item['nina_state']
            labels = item['labels']
            ai = item['ai']

            # Timestamp
            ts_item = QTableWidgetItem(item['timestamp'])
            self.table.setItem(row, 0, ts_item)
            
            # ML Prediction
            if ml:
                ml_open = to_bool(ml.get('roof_open'))
                ml_text = "🟢 OPEN" if ml_open else "🔴 CLOSED"
                ml_item = QTableWidgetItem(ml_text)
                ml_item.setForeground(QBrush(QColor("#10b981" if ml_open else "#ef4444")))
            else:
                ml_item = QTableWidgetItem("--")
            self.table.setItem(row, 1, ml_item)
            
            # Confidence
            if ml:
                conf = ml.get('confidence', 0) * 100
                conf_item = QTableWidgetItem(f"{conf:.1f}%")
                # Color by confidence level
                if conf >= 95:
                    conf_item.setForeground(QBrush(QColor("#10b981")))
                elif conf >= 80:
                    conf_item.setForeground(QBrush(QColor("#f59e0b")))
                else:
                    conf_item.setForeground(QBrush(QColor("#ef4444")))
            else:
                conf_item = QTableWidgetItem("--")
            self.table.setItem(row, 2, conf_item)
            
            # NINA State
            if nina.get('available'):
                nina_open = to_bool(nina.get('roof_open'))
                nina_text = "🟢 OPEN" if nina_open else "🔴 CLOSED"
                nina_item = QTableWidgetItem(nina_text)
            else:
                nina_item = QTableWidgetItem("⚠️ N/A")
                nina_item.setForeground(QBrush(QColor("#888")))
            self.table.setItem(row, 3, nina_item)
            
            # ML vs NINA
            if ml and nina.get('available'):
                match = to_bool(ml.get('roof_open')) == to_bool(nina.get('roof_open'))
                match_item = QTableWidgetItem("✅" if match else "❌")
                match_item.setForeground(QBrush(QColor("#10b981" if match else "#ef4444")))
            else:
                match_item = QTableWidgetItem("--")
            self.table.setItem(row, 4, match_item)
            
            # Manual Label
            if labels.get('labeled_at'):
                label_open = to_bool(labels.get('roof_open'))
                label_text = "🟢 OPEN" if label_open else "🔴 CLOSED"
                label_item = QTableWidgetItem(f"📝 {label_text}")
            else:
                label_item = QTableWidgetItem("⬜ --")
                label_item.setForeground(QBrush(QColor("#888")))
            self.table.setItem(row, 5, label_item)
            
            # ML vs Label
            if ml and labels.get('labeled_at'):
                match = to_bool(ml.get('roof_open')) == to_bool(labels.get('roof_open'))
                mlabel_item = QTableWidgetItem("✅" if match else "❌")
                mlabel_item.setForeground(QBrush(QColor("#10b981" if match else "#ef4444")))
            else:
                mlabel_item = QTableWidgetItem("--")
            self.table.setItem(row, 6, mlabel_item)

            # AI Prediction
            if ai:
                ai_open = bool(ai.get('roof_open'))
                ai_item = QTableWidgetItem("🟢 OPEN" if ai_open else "🔴 CLOSED")
                ai_item.setForeground(QBrush(QColor("#10b981" if ai_open else "#ef4444")))
            else:
                ai_item = QTableWidgetItem("--")
                ai_item.setForeground(QBrush(QColor("#888")))
            self.table.setItem(row, 7, ai_item)

            # AI vs NINA
            self.table.setItem(row, 8, self._match_cell(
                ai and nina.get('available'),
                ai and bool(ai.get('roof_open')) == to_bool(nina.get('roof_open'))))

            # AI vs Label
            self.table.setItem(row, 9, self._match_cell(
                ai and labels.get('labeled_at'),
                ai and bool(ai.get('roof_open')) == to_bool(labels.get('roof_open'))))

            for col, cell in enumerate(self._jev_cells(item['jev_view']), start=10):
                self.table.setItem(row, col, cell)

            # Folder
            folder_item = QTableWidgetItem(item['folder'])
            self.table.setItem(row, self.FOLDER_COLUMN, folder_item)

            # A cell widget per row made this table the slowest thing in the tool;
            # rows open on double-click instead.
            open_item = QTableWidgetItem("→")
            open_item.setToolTip("Double-click the row to open it in the Labeling tab")
            open_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 14, open_item)

    def _jev_cells(self, view: dict) -> list:
        """Jev Roof / Jev Sky / Jev vs Label cells for one row."""
        jev = jev_block(view)
        if not jev:
            cells = [QTableWidgetItem("--") for _ in range(3)]
            for c in cells:
                c.setForeground(QBrush(QColor("#888")))
            return cells
        if "roof_open" in jev:
            roof = QTableWidgetItem(f"{'🟢 OPEN' if jev['roof_open'] else '🔴 CLOSED'} "
                                    f"{jev.get('roof_confidence', 0):.0%}")
            roof.setForeground(QBrush(QColor("#10b981" if jev['roof_open'] else "#ef4444")))
        else:
            roof = QTableWidgetItem("--")
        sky = QTableWidgetItem(f"{jev['sky_condition']} {jev.get('sky_confidence', 0):.0%}"
                               if jev.get('sky_condition') else "--")
        kinds = conflict_kinds(view)
        if not (view.get('labels') or {}).get('labeled_at'):
            verdict = QTableWidgetItem("--")
        elif not kinds:
            verdict = self._match_cell(True, True)
        else:
            corroborated = is_corroborated(view)
            verdict = QTableWidgetItem(("‼️ " if corroborated else "❌ ") + "+".join(kinds))
            verdict.setForeground(QBrush(QColor("#f472b6" if corroborated else "#ef4444")))
        return [roof, sky, verdict]
    
    def _match_cell(self, applicable, is_match) -> QTableWidgetItem:
        """Build a ✅/❌ cell, or '--' when the comparison doesn't apply."""
        if not applicable:
            return QTableWidgetItem("--")
        item = QTableWidgetItem("✅" if is_match else "❌")
        item.setForeground(QBrush(QColor("#10b981" if is_match else "#ef4444")))
        return item

    def _on_row_activated(self, row: int, _column: int):
        if 0 <= row < len(self.filtered_data):
            self.go_to_sample(self.filtered_data[row]['index'])

    def go_to_sample(self, index: int):
        """Emit signal to navigate to sample."""
        self.navigate_to_sample.emit(index)

    # ── AI batch run ──────────────────────────────────────────────────────────

    def run_ai_on_filtered(self):
        """Send every currently-filtered frame that has a lum image to the AI labeler."""
        jobs = [
            {'cal_path': str(item['cal_path']), 'lum_path': str(item['lum']),
             'timestamp': item['timestamp']}
            for item in self.filtered_data if item.get('lum')
        ]
        if not jobs:
            QMessageBox.information(self, "Run AI", "No filtered rows have a lum frame to send.")
            return

        from .ai_labeler import AI_COST_PER_FRAME, ai_backend_label
        est = len(jobs) * AI_COST_PER_FRAME
        reply = QMessageBox.question(
            self, "Run AI on filtered",
            f"Send {len(jobs)} frame(s) to {ai_backend_label()} (~${est:.2f})?\n\n"
            f"This overwrites any existing AI suggestion on these frames and runs "
            f"image-only (no hints).",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        from .ai_worker import AiLabelWorker
        self.ai_run_btn.setEnabled(False)
        self.refresh_btn.setEnabled(False)
        self.filter_combo.setEnabled(False)
        self.ai_progress.setVisible(True)
        self.ai_progress.setValue(0)

        join_worker(self._batch_worker)   # the previous run's thread, before replacing it
        self._batch_worker = AiLabelWorker(jobs)
        self._batch_worker.progress.connect(self._on_batch_progress)
        self._batch_worker.completed.connect(self._on_batch_done)
        self._batch_worker.start()

    def shutdown(self):
        stop_worker(self._batch_worker)

    def _on_batch_progress(self, done: int, total: int, msg: str):
        self.ai_progress.setValue(int(done / total * 100) if total else 0)
        self.ai_accuracy_label.setText(f"AI: {done}/{total} — {msg[:40]}")

    def _on_batch_done(self, labelled: int, failed: int, error: str):
        self.ai_run_btn.setEnabled(True)
        self.refresh_btn.setEnabled(True)
        self.filter_combo.setEnabled(True)
        self.ai_progress.setVisible(False)
        msg = f"AI labelled {labelled} frame(s); {failed} failed."
        if self._batch_worker is not None:
            msg += f"\n\nUsage: {self._batch_worker.tally.summary()}"
        if failed and error:
            msg += f"\n\nLast error: {error}"
        QMessageBox.information(self, "Run AI complete", msg)
        self.refresh_data()

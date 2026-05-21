from qt.core import (
    QDialog, QVBoxLayout, QPushButton, QLabel, QProgressDialog, Qt,
    QApplication, QCheckBox, QComboBox
)
from calibre.gui2.actions import InterfaceAction
from calibre.gui2 import error_dialog, info_dialog
from urllib import request

# Import by relative package path so zip filename changes do not break imports.
try:
    from .main import MissingBookLogic
except Exception:
    # Keep the plugin loadable even if logic import fails, so users can see it in toolbar config.
    MissingBookLogic = None


class MissingBooksUI(InterfaceAction):
    # This name MUST match what you put in the 'actual_plugin' field in __init__.py
    name = 'Missing Book Finder'

    # action_spec = (text, icon_path, tooltip, keyboard_shortcut)
    # Use bundled icon so action appears as a toolbar icon.
    action_spec = ('Missing Books', 'icon.png', 'Find missing books in library', None)

    def genesis(self):
        # This setup happens when Calibre starts.
        # We connect the button click to our menu function.
        self.qaction.triggered.connect(self.show_menu)

    def show_menu(self):
        d = QDialog(self.gui)
        d.setWindowTitle('Missing Books Scanner')
        layout = QVBoxLayout()
        d.setLayout(layout)

        layout.addWidget(QLabel("<b>What would you like to scan?</b>"))
        layout.addWidget(QLabel("Results are exported as CSV to your Desktop."))

        btn_series = QPushButton('1) Scan Missing Books by Series', d)
        btn_series.clicked.connect(lambda: self.start_scan(d, mode='series'))
        layout.addWidget(btn_series)

        btn_author = QPushButton('2) Scan Missing Books by Author', d)
        btn_author.clicked.connect(lambda: self.start_scan(d, mode='author'))
        layout.addWidget(btn_author)

        btn_recs = QPushButton('3) Recommendations (Coming Soon)', d)
        btn_recs.clicked.connect(lambda: self.show_recommendations_placeholder(d))
        layout.addWidget(btn_recs)

        btn_diag = QPushButton('Diagnostics', d)
        btn_diag.clicked.connect(lambda: self.show_diagnostics(d))
        layout.addWidget(btn_diag)

        btn_close = QPushButton('Cancel', d)
        btn_close.clicked.connect(d.reject)
        layout.addWidget(btn_close)

        d.exec_()

    def _normalize_category_values(self, value):
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            return [str(v).strip() for v in value if str(v).strip()]
        text = str(value).strip()
        if not text:
            return []
        if ',' in text:
            return [p.strip() for p in text.split(',') if p.strip()]
        return [text]

    def _get_category_field_key(self, db):
        candidates = []
        for key in db.field_metadata.custom_field_keys():
            meta = db.field_metadata[key]
            haystack = ('%s %s' % (meta.get('name', ''), meta.get('label', ''))).lower()
            if 'category' in haystack:
                candidates.append(key)
        if candidates:
            return sorted(candidates)[0]
        return 'tags'

    def _get_available_categories(self, db, category_field_key):
        seen = set()
        for book_id in db.all_book_ids():
            values = self._normalize_category_values(db.field_for(category_field_key, book_id))
            seen.update(values)
        return sorted(seen, key=lambda v: v.lower())

    def _is_book_in_category(self, db, book_id, category_field_key, selected_category):
        if not selected_category:
            return True
        selected = selected_category.strip().lower()
        if not selected:
            return True
        values = self._normalize_category_values(db.field_for(category_field_key, book_id))
        return any(v.lower() == selected for v in values)

    def _get_unique_authors(self, db, category_field_key=None, selected_category=''):
        # authors field returns list values per book, so flatten and dedupe.
        all_authors = []
        for book_id in db.all_book_ids():
            if category_field_key and not self._is_book_in_category(db, book_id, category_field_key, selected_category):
                continue
            authors = db.field_for('authors', book_id) or []
            all_authors.extend(authors)
        return sorted({a for a in all_authors if a})

    def _get_series_author_map(self, db, category_field_key=None, selected_category=''):
        series_author_map = {}
        for book_id in db.all_book_ids():
            if category_field_key and not self._is_book_in_category(db, book_id, category_field_key, selected_category):
                continue
            series = db.field_for('series', book_id)
            if series:
                authors = db.field_for('authors', book_id) or []
                bucket = series_author_map.setdefault(series, set())
                for author in authors:
                    if author:
                        bucket.add(author)
        return {series: sorted(authors) for series, authors in series_author_map.items()}

    def start_scan(self, dialog, mode):
        dialog.accept()

        if MissingBookLogic is None:
            return error_dialog(
                self.gui,
                'Plugin Load Error',
                'The plugin logic failed to import. Reinstall the latest ZIP and restart Calibre.',
                show=True
            )

        db = self.gui.current_db.new_api
        logic = MissingBookLogic(db)
        scan_options = self.get_scan_options(mode)
        if scan_options is None:
            return
        only_future_releases = scan_options.get('only_future_releases', False)
        selected_category = scan_options.get('selected_category', '')
        category_field_key = scan_options.get('category_field_key')

        progress = QProgressDialog('Preparing scan...', 'Cancel', 0, 100, self.gui)
        progress.setWindowTitle('Missing Book Finder - Scan Progress')
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.show()

        def progress_callback(percent, message):
            progress.setLabelText(message)
            progress.setValue(max(0, min(100, int(percent))))
            QApplication.processEvents()

        def is_cancelled():
            QApplication.processEvents()
            return progress.wasCanceled()

        try:
            if mode == 'series':
                series_author_map = self._get_series_author_map(
                    db, category_field_key=category_field_key, selected_category=selected_category
                )
                if not series_author_map:
                    return error_dialog(self.gui, 'No Series Found',
                                        'No series data exists for the selected category.', show=True)
                self.gui.status_bar.show_message(
                    'Running series scan (using cached results where possible)...', 6000
                )
                missing = logic.scan_missing_for_series(
                    series_author_map,
                    progress_callback=progress_callback,
                    is_cancelled=is_cancelled,
                    only_future_releases=only_future_releases
                )
                if not missing:
                    progress.close()
                    return info_dialog(self.gui, 'No Missing Series Books',
                                       'No missing series volumes were found for the selected options.', show=True)
                filename = logic.export_to_csv(
                    missing, 'Calibre_Missing_Series_Books.csv',
                    progress_callback=progress_callback, is_cancelled=is_cancelled
                )
                progress.close()
                return info_dialog(
                    self.gui,
                    'Series Scan Complete',
                    'Found %d missing books.\nCSV created at:\n%s' % (len(missing), filename),
                    show=True
                )

            if mode == 'author':
                authors_to_scan = self._get_unique_authors(
                    db, category_field_key=category_field_key, selected_category=selected_category
                )
                if not authors_to_scan:
                    return error_dialog(self.gui, 'No Authors Found',
                                        'No authors were found for the selected category.', show=True)
                self.gui.status_bar.show_message(
                    'Running author scan (using cached results where possible)...', 6000
                )
                missing = logic.scan_missing_for_authors(
                    authors_to_scan,
                    progress_callback=progress_callback,
                    is_cancelled=is_cancelled,
                    only_future_releases=only_future_releases
                )
                if not missing:
                    progress.close()
                    return info_dialog(self.gui, 'No Missing Author Books',
                                       'No missing author titles were found for the selected options.', show=True)
                filename = logic.export_to_csv(
                    missing, 'Calibre_Missing_Author_Books.csv',
                    progress_callback=progress_callback, is_cancelled=is_cancelled
                )
                progress.close()
                return info_dialog(
                    self.gui,
                    'Author Scan Complete',
                    'Found %d missing books.\nCSV created at:\n%s' % (len(missing), filename),
                    show=True
                )

            progress.close()
            return error_dialog(self.gui, 'Invalid Scan Mode',
                                'Please choose a valid scan option.', show=True)
        except Exception as e:
            progress.close()
            if 'cancelled' in str(e).lower():
                return info_dialog(self.gui, 'Scan Cancelled',
                                   'The scan was cancelled by the user.', show=True)
            error_dialog(self.gui, 'Scan Failed', f'An error occurred: {str(e)}', show=True)

    def get_scan_options(self, mode):
        d = QDialog(self.gui)
        db = self.gui.current_db.new_api
        mode_label = 'Series' if mode == 'series' else 'Author'
        d.setWindowTitle('Scan Options - %s' % mode_label)
        layout = QVBoxLayout()
        d.setLayout(layout)

        layout.addWidget(QLabel('<b>Choose scan options:</b>'))
        only_future = QCheckBox('Only future releases', d)
        only_future.setChecked(False)
        layout.addWidget(only_future)
        layout.addWidget(QLabel('When checked, only titles with a release year later than this year are kept.'))

        category_field_key = self._get_category_field_key(db)
        categories = self._get_available_categories(db, category_field_key)
        category_combo = QComboBox(d)
        category_combo.addItem('All categories', '')
        for category in categories:
            category_combo.addItem(category, category)
        layout.addWidget(QLabel('Category filter:'))
        layout.addWidget(category_combo)

        btn_start = QPushButton('Start Scan', d)
        btn_cancel = QPushButton('Cancel', d)

        btn_start.clicked.connect(d.accept)
        btn_cancel.clicked.connect(d.reject)
        layout.addWidget(btn_start)
        layout.addWidget(btn_cancel)

        if d.exec_() != QDialog.DialogCode.Accepted:
            return None

        return {
            'only_future_releases': only_future.isChecked(),
            'selected_category': category_combo.currentData() or '',
            'category_field_key': category_field_key,
        }

    def show_recommendations_placeholder(self, dialog):
        dialog.accept()
        info_dialog(
            self.gui,
            'Recommendations - Coming Soon',
            'The recommendation engine is planned and will be added in a later release.',
            show=True
        )

    def _http_status(self, url):
        try:
            req = request.Request(url, headers={'User-Agent': 'CalibreMissingBookFinder/1.1'})
            with request.urlopen(req, timeout=8) as response:
                return 'OK (%s)' % response.status
        except Exception as e:
            return 'ERROR (%s)' % str(e)

    def show_diagnostics(self, dialog):
        dialog.accept()

        details = []
        details.append('Plugin Action Name: %s' % self.name)
        details.append('QAction Created: %s' % ('yes' if self.qaction is not None else 'no'))
        details.append('Logic Import: %s' % ('OK' if MissingBookLogic is not None else 'FAILED'))

        try:
            db = self.gui.current_db.new_api
            book_ids = db.all_book_ids()
            details.append('Database API: OK')
            details.append('Library Book Count: %d' % len(book_ids))

            series_count = 0
            author_count = 0
            for book_id in book_ids:
                if db.field_for('series', book_id):
                    series_count += 1
                if db.field_for('authors', book_id):
                    author_count += 1
            details.append('Books with Series Field: %d' % series_count)
            details.append('Books with Author Field: %d' % author_count)
        except Exception as e:
            details.append('Database API: ERROR (%s)' % str(e))

        if MissingBookLogic is not None:
            try:
                logic = MissingBookLogic(self.gui.current_db.new_api)
                details.append('Cache Path: %s' % logic.cache_path)
            except Exception as e:
                details.append('Cache Path: ERROR (%s)' % str(e))

        details.append(
            'Open Library Reachability: %s' %
            self._http_status('https://openlibrary.org/search.json?q=test&limit=1')
        )
        details.append(
            'Google Books Reachability: %s' %
            self._http_status('https://www.googleapis.com/books/v1/volumes?q=test&maxResults=1')
        )

        info_dialog(
            self.gui,
            'Missing Book Finder - Diagnostics',
            '\n'.join(details),
            show=True
        )
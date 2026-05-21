import csv
import datetime
import json
import os
import re
import time
from urllib import parse, request

from calibre.constants import config_dir


class MissingBookLogic:
    CSV_FIELDS = [
        'Missing Book Title', 'Series Name', 'Series Number', 'Release Date',
        'Author', 'Content Tags', 'Present', 'Record Added Date', 'Cover Image Path', 'Book Info URL'
    ]
    CACHE_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days
    ENGLISH_CODES = {'en', 'eng', '/languages/eng'}
    REPORTS_DIR_NAME = 'Missing Books Reports'
    EXPLICIT_KEYWORDS = {
        'erotica', 'erotic', 'sexual', 'sex', 'adult', 'bdsm', 'smut',
        'explicit', 'new adult', 'harem', 'reverse harem'
    }
    CACHE_SCHEMA_VERSION = 2

    def __init__(self, db):
        self.db = db
        self.owned_titles = self._load_owned_titles()
        self.cache_path = os.path.join(config_dir, 'plugins', 'missing_book_finder_cache.json')
        self.cache = self._load_cache()

    def _load_owned_titles(self):
        titles = self.db.all_field_for('title', self.db.all_book_ids())
        # Calibre can return either a list or a {book_id: value} mapping.
        if isinstance(titles, dict):
            values = titles.values()
        else:
            values = titles
        return {self._normalize(t) for t in values if t}

    def _normalize(self, value):
        # Calibre custom metadata can occasionally surface non-string values.
        if value is None:
            return ''
        return str(value).strip().lower()

    def _load_cache(self):
        if not os.path.exists(self.cache_path):
            return {'version': self.CACHE_SCHEMA_VERSION, 'author': {}, 'series': {}}

        try:
            with open(self.cache_path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
                if payload.get('version') != self.CACHE_SCHEMA_VERSION:
                    return {'version': self.CACHE_SCHEMA_VERSION, 'author': {}, 'series': {}}
                payload.setdefault('author', {})
                payload.setdefault('series', {})
                return payload
        except Exception:
            return {'version': self.CACHE_SCHEMA_VERSION, 'author': {}, 'series': {}}

    def _save_cache(self):
        parent = os.path.dirname(self.cache_path)
        if not os.path.exists(parent):
            os.makedirs(parent)
        self.cache['version'] = self.CACHE_SCHEMA_VERSION
        with open(self.cache_path, 'w', encoding='utf-8') as f:
            json.dump(self.cache, f, ensure_ascii=True, indent=2)

    def _http_json(self, url):
        req = request.Request(url, headers={'User-Agent': 'CalibreMissingBookFinder/1.1'})
        with request.urlopen(req, timeout=20) as response:
            raw = response.read()
        return json.loads(raw.decode('utf-8'))

    def _http_text(self, url):
        req = request.Request(url, headers={'User-Agent': 'CalibreMissingBookFinder/1.1'})
        with request.urlopen(req, timeout=20) as response:
            raw = response.read()
        return raw.decode('utf-8', errors='ignore')

    def _desktop_reports_dir(self):
        desktop = os.path.join(os.path.expanduser('~'), 'Desktop')
        reports_dir = os.path.join(desktop, self.REPORTS_DIR_NAME)
        if not os.path.exists(reports_dir):
            os.makedirs(reports_dir)
        return reports_dir

    def _is_english_openlibrary_doc(self, doc):
        langs = doc.get('language') or []
        normalized = {self._normalize(l) for l in langs}
        return bool(normalized & self.ENGLISH_CODES)

    def _extract_series_number(self, *candidates):
        # Best-effort parser for common numbering patterns.
        patterns = [
            r'(?:book|bk)\s*#?\s*(\d+)',
            r'(?:volume|vol)\.?\s*(\d+)',
            r'(?:series)\s*#?\s*(\d+)',
            r'(?:part)\s*#?\s*(\d+)',
            r'#\s*(\d+)',
            r'\((\d+)\)',
        ]
        for raw in candidates:
            text = str(raw or '')
            if not text:
                continue
            for pattern in patterns:
                match = re.search(pattern, text, flags=re.IGNORECASE)
                if match:
                    return match.group(1)
        return 'Unknown'

    def _join_content_tags(self, *tag_sources):
        tags = []
        seen = set()
        for source in tag_sources:
            if not source:
                continue
            values = source if isinstance(source, (list, tuple, set)) else [source]
            for value in values:
                text = str(value or '').strip()
                if not text:
                    continue
                normalized = self._normalize(text)
                if normalized in seen:
                    continue
                seen.add(normalized)
                tags.append(text)
        if not tags:
            return 'Unknown'
        return '; '.join(tags[:12])

    def _extract_series_name_from_text(self, *candidates):
        # Try to parse "Something Series" from title/subtitle when API omits structured field.
        for raw in candidates:
            text = str(raw or '')
            if not text:
                continue
            match = re.search(r'([A-Za-z0-9\'\-\s]+series)', text, flags=re.IGNORECASE)
            if match:
                value = match.group(1).strip()
                return value[:1].upper() + value[1:]
        return 'N/A'

    def _is_unknown_value(self, value):
        return self._normalize(value) in {'', 'unknown', 'n/a', 'none'}

    def _report_progress(self, progress_callback, percent, message):
        if progress_callback:
            progress_callback(percent, message)

    def _check_cancelled(self, is_cancelled):
        if is_cancelled and is_cancelled():
            raise RuntimeError('Scan cancelled by user.')

    def _detect_explicit_flag(self, *candidates):
        text = ' '.join([self._normalize(c) for c in candidates if c])
        if not text:
            return 'No'
        for keyword in self.EXPLICIT_KEYWORDS:
            if keyword in text:
                return 'Yes'
        return 'No'

    def _from_open_library_author(self, author_name):
        encoded = parse.quote_plus(author_name)
        url = f'https://openlibrary.org/search.json?author={encoded}&limit=100'
        data = self._http_json(url)

        books = []
        for doc in data.get('docs', []):
            if not self._is_english_openlibrary_doc(doc):
                continue
            title = doc.get('title')
            if not title:
                continue
            series_name = 'N/A'
            if doc.get('series'):
                series_name = doc['series'][0]
            series_number = doc.get('series_position') or self._extract_series_number(
                title, doc.get('subtitle')
            )
            if series_name == 'N/A':
                series_name = self._extract_series_name_from_text(title, doc.get('subtitle'))
            books.append({
                'Missing Book Title': title,
                'Series Name': series_name,
                'Series Number': series_number,
                'Release Date': doc.get('first_publish_year') or 'Unknown',
                'Author': (doc.get('author_name') or [author_name])[0],
                'Content Tags': self._join_content_tags(doc.get('subject')),
                'Present': self._detect_explicit_flag(
                    doc.get('subject'),
                    title,
                    doc.get('subtitle')
                ),
                'Cover URL': (
                    'https://covers.openlibrary.org/b/id/%s-M.jpg' % doc.get('cover_i')
                    if doc.get('cover_i') else ''
                ),
                'Book Info URL': (
                    'https://openlibrary.org%s' % doc.get('key')
                    if doc.get('key') else ''
                ),
            })
        return books

    def _from_open_library_series(self, series_name):
        encoded = parse.quote_plus('series:"%s"' % series_name)
        url = f'https://openlibrary.org/search.json?q={encoded}&limit=100'
        data = self._http_json(url)

        books = []
        for doc in data.get('docs', []):
            if not self._is_english_openlibrary_doc(doc):
                continue
            title = doc.get('title')
            if not title:
                continue
            source_series = series_name
            if doc.get('series'):
                source_series = doc['series'][0]
            books.append({
                'Missing Book Title': title,
                'Series Name': source_series,
                'Series Number': doc.get('series_position') or self._extract_series_number(
                    title, doc.get('subtitle'), source_series
                ),
                'Release Date': doc.get('first_publish_year') or 'Unknown',
                'Author': (doc.get('author_name') or ['Unknown'])[0],
                'Content Tags': self._join_content_tags(doc.get('subject')),
                'Present': self._detect_explicit_flag(
                    doc.get('subject'),
                    title,
                    doc.get('subtitle')
                ),
                'Cover URL': (
                    'https://covers.openlibrary.org/b/id/%s-M.jpg' % doc.get('cover_i')
                    if doc.get('cover_i') else ''
                ),
                'Book Info URL': (
                    'https://openlibrary.org%s' % doc.get('key')
                    if doc.get('key') else ''
                ),
            })
        return books

    def _from_google_books(self, query, is_author):
        encoded = parse.quote_plus(query)
        if is_author:
            q = f'inauthor:{encoded}'
        else:
            q = f'intitle:{encoded}'
        url = f'https://www.googleapis.com/books/v1/volumes?q={q}&langRestrict=en&maxResults=40'
        data = self._http_json(url)

        books = []
        for item in data.get('items', []):
            info = item.get('volumeInfo', {})
            if self._normalize(info.get('language')) != 'en':
                continue
            title = info.get('title')
            if not title:
                continue
            published = info.get('publishedDate', 'Unknown')
            authors = info.get('authors') or ['Unknown']
            subtitle = info.get('subtitle', '')
            gb_series = info.get('seriesInfo', {}).get('bookDisplayNumber', '')
            gb_series_name = info.get('seriesInfo', {}).get('seriesBookType', '')
            series_name = query if not is_author else self._extract_series_name_from_text(title, subtitle)
            if not is_author:
                series_name = query
            elif gb_series_name:
                series_name = gb_series_name
            books.append({
                'Missing Book Title': title,
                'Series Name': series_name or 'N/A',
                'Series Number': self._extract_series_number(gb_series, title, subtitle),
                'Release Date': published,
                'Author': authors[0],
                'Content Tags': self._join_content_tags(info.get('categories')),
                'Present': (
                    'Yes' if self._normalize(info.get('maturityRating')) == 'mature'
                    else self._detect_explicit_flag(
                        title,
                        subtitle,
                        info.get('categories'),
                        info.get('description')
                    )
                ),
                'Cover URL': (
                    info.get('imageLinks', {}).get('smallThumbnail')
                    or info.get('imageLinks', {}).get('thumbnail')
                    or ''
                ),
                'Book Info URL': info.get('infoLink', ''),
            })
        return books

    def _search_openlibrary_by_title_author(self, title, author):
        q = parse.quote_plus('%s %s' % (title or '', author or ''))
        url = 'https://openlibrary.org/search.json?q=%s&limit=20' % q
        data = self._http_json(url)
        for doc in data.get('docs', []):
            if not self._is_english_openlibrary_doc(doc):
                continue
            candidate_title = self._normalize(doc.get('title'))
            if candidate_title and candidate_title != self._normalize(title):
                continue
            doc_authors = {self._normalize(a) for a in (doc.get('author_name') or [])}
            if author and doc_authors and self._normalize(author) not in doc_authors:
                continue
            series_name = (doc.get('series') or ['N/A'])[0]
            return {
                'Series Name': series_name,
                'Series Number': doc.get('series_position') or self._extract_series_number(
                    doc.get('title'), doc.get('subtitle')
                ),
                'Content Tags': self._join_content_tags(doc.get('subject')),
                'Present': self._detect_explicit_flag(doc.get('subject'), doc.get('title'), doc.get('subtitle')),
                'Cover URL': (
                    'https://covers.openlibrary.org/b/id/%s-M.jpg' % doc.get('cover_i')
                    if doc.get('cover_i') else ''
                ),
                'Book Info URL': ('https://openlibrary.org%s' % doc.get('key')) if doc.get('key') else '',
            }
        return {}

    def _search_google_by_title_author(self, title, author):
        q = parse.quote_plus('intitle:%s inauthor:%s' % (title or '', author or ''))
        url = 'https://www.googleapis.com/books/v1/volumes?q=%s&langRestrict=en&maxResults=20' % q
        data = self._http_json(url)
        for item in data.get('items', []):
            info = item.get('volumeInfo', {})
            if self._normalize(info.get('language')) != 'en':
                continue
            candidate_title = self._normalize(info.get('title'))
            if candidate_title and candidate_title != self._normalize(title):
                continue
            info_authors = {self._normalize(a) for a in (info.get('authors') or [])}
            if author and info_authors and self._normalize(author) not in info_authors:
                continue
            subtitle = info.get('subtitle', '')
            return {
                'Series Name': self._extract_series_name_from_text(info.get('title'), subtitle),
                'Series Number': self._extract_series_number(
                    info.get('seriesInfo', {}).get('bookDisplayNumber', ''),
                    info.get('title'),
                    subtitle
                ),
                'Content Tags': self._join_content_tags(info.get('categories')),
                'Present': (
                    'Yes' if self._normalize(info.get('maturityRating')) == 'mature'
                    else self._detect_explicit_flag(
                        info.get('title'),
                        subtitle,
                        info.get('categories'),
                        info.get('description')
                    )
                ),
                'Cover URL': (
                    info.get('imageLinks', {}).get('smallThumbnail')
                    or info.get('imageLinks', {}).get('thumbnail')
                    or ''
                ),
                'Book Info URL': info.get('infoLink', ''),
            }
        return {}

    def _scrape_storygraph_metadata(self, title, author):
        # Best-effort HTML scrape fallback. If StoryGraph markup changes, this safely returns {}.
        query = parse.quote_plus('%s %s' % (title or '', author or ''))
        url = 'https://app.thestorygraph.com/browse?search_term=%s' % query
        try:
            html = self._http_text(url)
        except Exception:
            return {}

        series_match = re.search(
            r'(?:Series|Book)\s*#?\s*(\d+(?:\.\d+)?)',
            html,
            flags=re.IGNORECASE
        )
        tag_matches = re.findall(
            r'>([A-Za-z][A-Za-z0-9 \-]{2,40})<',
            html
        )
        likely_tags = []
        for t in tag_matches:
            normalized = self._normalize(t)
            if normalized in {'series', 'book', 'author', 'search', 'browse'}:
                continue
            likely_tags.append(t.strip())
            if len(likely_tags) >= 6:
                break

        return {
            'Series Number': series_match.group(1) if series_match else '',
            'Content Tags': self._join_content_tags(likely_tags) if likely_tags else '',
        }

    def _scrape_fable_metadata(self, title, author):
        # Best-effort HTML scrape fallback. If Fable markup changes, this safely returns {}.
        query = parse.quote_plus('%s %s' % (title or '', author or ''))
        url = 'https://fable.co/search?q=%s' % query
        try:
            html = self._http_text(url)
        except Exception:
            return {}

        series_match = re.search(
            r'(?:Series|Book)\s*#?\s*(\d+(?:\.\d+)?)',
            html,
            flags=re.IGNORECASE
        )
        tag_matches = re.findall(
            r'>([A-Za-z][A-Za-z0-9 \-]{2,40})<',
            html
        )
        likely_tags = []
        for t in tag_matches:
            normalized = self._normalize(t)
            if normalized in {'series', 'book', 'author', 'search', 'discover'}:
                continue
            likely_tags.append(t.strip())
            if len(likely_tags) >= 6:
                break

        return {
            'Series Number': series_match.group(1) if series_match else '',
            'Content Tags': self._join_content_tags(likely_tags) if likely_tags else '',
        }

    def _enrich_rows_with_fallback(self, rows, progress_callback=None, is_cancelled=None, start_pct=55, end_pct=85):
        enriched = []
        total = max(1, len(rows))
        for index, row in enumerate(rows, start=1):
            self._check_cancelled(is_cancelled)
            title = row.get('Missing Book Title', '')
            author = row.get('Author', '')
            need_series = self._is_unknown_value(row.get('Series Name')) or self._is_unknown_value(row.get('Series Number'))
            need_tags = self._is_unknown_value(row.get('Content Tags'))
            need_present = self._is_unknown_value(row.get('Present'))
            need_cover = self._is_unknown_value(row.get('Cover URL'))
            need_link = self._is_unknown_value(row.get('Book Info URL'))

            if not (need_series or need_tags or need_present or need_cover or need_link):
                enriched.append(row)
                continue

            openlib = self._search_openlibrary_by_title_author(title, author)
            google = self._search_google_by_title_author(title, author)
            storygraph = {}
            fable = {}
            if need_series or need_tags:
                storygraph = self._scrape_storygraph_metadata(title, author)
                fable = self._scrape_fable_metadata(title, author)

            if self._is_unknown_value(row.get('Series Name')):
                row['Series Name'] = openlib.get('Series Name') or google.get('Series Name') or 'N/A'
            if self._is_unknown_value(row.get('Series Number')):
                row['Series Number'] = (
                    openlib.get('Series Number')
                    or google.get('Series Number')
                    or storygraph.get('Series Number')
                    or fable.get('Series Number')
                    or 'Unknown'
                )
            if self._is_unknown_value(row.get('Content Tags')):
                row['Content Tags'] = (
                    openlib.get('Content Tags')
                    or google.get('Content Tags')
                    or storygraph.get('Content Tags')
                    or fable.get('Content Tags')
                    or 'Unknown'
                )

            # If either source flags explicit, keep Yes.
            explicit_values = [self._normalize(row.get('Present')), self._normalize(openlib.get('Present')), self._normalize(google.get('Present'))]
            row['Present'] = 'Yes' if 'yes' in explicit_values else 'No'

            if self._is_unknown_value(row.get('Cover URL')):
                row['Cover URL'] = openlib.get('Cover URL') or google.get('Cover URL') or ''
            if self._is_unknown_value(row.get('Book Info URL')):
                row['Book Info URL'] = openlib.get('Book Info URL') or google.get('Book Info URL') or ''

            enriched.append(row)
            percent = start_pct + int((end_pct - start_pct) * (index / total))
            self._report_progress(progress_callback, percent, 'Enriching metadata... (%d/%d)' % (index, total))
            time.sleep(0.1)
        return enriched

    def _is_cache_fresh(self, lookup_type, lookup_key):
        section = self.cache.get(lookup_type, {})
        key = self._normalize(lookup_key)
        entry = section.get(key)
        if not entry:
            return False
        age = time.time() - entry.get('updated_at', 0)
        return age < self.CACHE_TTL_SECONDS

    def _get_cached(self, lookup_type, lookup_key):
        key = self._normalize(lookup_key)
        return self.cache.get(lookup_type, {}).get(key, {}).get('results', [])

    def _set_cached(self, lookup_type, lookup_key, results):
        section = self.cache.setdefault(lookup_type, {})
        section[self._normalize(lookup_key)] = {
            'updated_at': int(time.time()),
            'results': results,
        }

    def _dedupe_books(self, rows):
        deduped = []
        seen = set()
        for row in rows:
            fingerprint = (
                self._normalize(row.get('Missing Book Title')),
                self._normalize(row.get('Series Name')),
                self._normalize(row.get('Author')),
            )
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            deduped.append(row)
        return deduped

    def _remove_owned(self, rows):
        missing = []
        for row in rows:
            if self._normalize(row.get('Missing Book Title')) not in self.owned_titles:
                missing.append(row)
        return missing

    def _safe_filename(self, value):
        text = self._normalize(value)
        clean = []
        for ch in text:
            if ch.isalnum() or ch in ('-', '_'):
                clean.append(ch)
            elif ch.isspace():
                clean.append('_')
        result = ''.join(clean).strip('_')
        return result[:80] or 'unknown'

    def _download_cover(self, url, destination_path):
        if not url:
            return ''
        try:
            req = request.Request(url, headers={'User-Agent': 'CalibreMissingBookFinder/1.1'})
            with request.urlopen(req, timeout=20) as response:
                data = response.read()
            with open(destination_path, 'wb') as f:
                f.write(data)
            return destination_path
        except Exception:
            return ''

    def _attach_cover_paths(self, data, output_filename, progress_callback=None, is_cancelled=None):
        base_name = os.path.splitext(output_filename)[0]
        reports_dir = self._desktop_reports_dir()
        covers_dir = os.path.join(reports_dir, base_name + '_covers')
        if not os.path.exists(covers_dir):
            os.makedirs(covers_dir)

        seen_url_to_path = {}
        total = max(1, len(data))
        for index, row in enumerate(data, start=1):
            self._check_cancelled(is_cancelled)
            cover_url = row.get('Cover URL') or ''
            if not cover_url:
                row['Cover Image Path'] = ''
                percent = 86 + int(10 * (index / total))
                self._report_progress(progress_callback, percent, 'Resolving covers... (%d/%d)' % (index, total))
                continue
            if cover_url in seen_url_to_path:
                row['Cover Image Path'] = seen_url_to_path[cover_url]
                percent = 86 + int(10 * (index / total))
                self._report_progress(progress_callback, percent, 'Resolving covers... (%d/%d)' % (index, total))
                continue

            title_part = self._safe_filename(row.get('Missing Book Title', ''))
            author_part = self._safe_filename(row.get('Author', ''))
            filename = '%s__%s.jpg' % (author_part, title_part)
            path = os.path.join(covers_dir, filename)
            saved_path = self._download_cover(cover_url, path)
            row['Cover Image Path'] = saved_path
            seen_url_to_path[cover_url] = saved_path
            percent = 86 + int(10 * (index / total))
            self._report_progress(progress_callback, percent, 'Resolving covers... (%d/%d)' % (index, total))

        return data

    def _filter_series_by_author(self, rows, expected_authors):
        if not expected_authors:
            return rows
        expected = {self._normalize(a) for a in expected_authors if a}
        if not expected:
            return rows

        filtered = []
        for row in rows:
            if self._normalize(row.get('Author')) in expected:
                filtered.append(row)
        return filtered

    def _extract_year(self, release_value):
        text = str(release_value or '')
        match = re.search(r'(\d{4})', text)
        if not match:
            return None
        try:
            return int(match.group(1))
        except Exception:
            return None

    def _filter_future_releases(self, rows, only_future_releases):
        if not only_future_releases:
            return rows
        current_year = datetime.datetime.now().year
        filtered = []
        for row in rows:
            year = self._extract_year(row.get('Release Date'))
            if year is not None and year > current_year:
                filtered.append(row)
        return filtered

    def scan_missing_for_series(
        self, series_author_map, progress_callback=None, is_cancelled=None, only_future_releases=False
    ):
        all_found = []
        total = max(1, len(series_author_map))
        for index, (series, expected_authors) in enumerate(series_author_map.items(), start=1):
            self._check_cancelled(is_cancelled)
            if not series:
                continue
            if self._is_cache_fresh('series', series):
                combined = self._get_cached('series', series)
            else:
                openlib = self._from_open_library_series(series)
                google = self._from_google_books(series, is_author=False)
                combined = self._dedupe_books(openlib + google)
                self._set_cached('series', series, combined)
                time.sleep(0.3)
            stricter = self._filter_series_by_author(combined, expected_authors)
            all_found.extend(stricter)
            percent = 5 + int(50 * (index / total))
            self._report_progress(progress_callback, percent, 'Scanning series... (%d/%d)' % (index, total))

        self._save_cache()
        missing = self._remove_owned(self._dedupe_books(all_found))
        missing = self._enrich_rows_with_fallback(
            missing, progress_callback=progress_callback, is_cancelled=is_cancelled, start_pct=55, end_pct=85
        )
        missing = self._filter_future_releases(missing, only_future_releases)
        return missing

    def scan_missing_for_authors(
        self, author_list, progress_callback=None, is_cancelled=None, only_future_releases=False
    ):
        all_found = []
        total = max(1, len(author_list))
        for index, author in enumerate(author_list, start=1):
            self._check_cancelled(is_cancelled)
            if not author:
                continue
            if self._is_cache_fresh('author', author):
                combined = self._get_cached('author', author)
            else:
                openlib = self._from_open_library_author(author)
                google = self._from_google_books(author, is_author=True)
                combined = self._dedupe_books(openlib + google)
                self._set_cached('author', author, combined)
                time.sleep(0.3)
            all_found.extend(combined)
            percent = 5 + int(50 * (index / total))
            self._report_progress(progress_callback, percent, 'Scanning authors... (%d/%d)' % (index, total))

        self._save_cache()
        missing = self._remove_owned(self._dedupe_books(all_found))
        missing = self._enrich_rows_with_fallback(
            missing, progress_callback=progress_callback, is_cancelled=is_cancelled, start_pct=55, end_pct=85
        )
        missing = self._filter_future_releases(missing, only_future_releases)
        return missing

    def export_to_csv(self, data, output_filename, progress_callback=None, is_cancelled=None):
        reports_dir = self._desktop_reports_dir()
        filename = os.path.join(reports_dir, output_filename)
        added_date = datetime.datetime.now().strftime('%Y-%m-%d')
        for row in data:
            row['Record Added Date'] = added_date
        self._report_progress(progress_callback, 86, 'Preparing cover downloads...')
        data = self._attach_cover_paths(
            data, output_filename, progress_callback=progress_callback, is_cancelled=is_cancelled
        )
        self._check_cancelled(is_cancelled)
        self._report_progress(progress_callback, 97, 'Writing CSV...')
        with open(filename, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=self.CSV_FIELDS, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(data)
        self._report_progress(progress_callback, 100, 'Complete')
        return filename
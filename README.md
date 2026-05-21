# Missing Book Finder (Calibre Plugin)

This plugin adds a toolbar action in Calibre to scan your library against online catalogs and find books you may be missing.

## Current Features

- Scan by **Series** and find potential missing volumes.
- Scan by **Author** and find potential missing titles.
- Uses **Open Library** and **Google Books**.
- Exports results to CSV on your Desktop:
  - `Calibre_Missing_Series_Books.csv`
  - `Calibre_Missing_Author_Books.csv`
- Keeps a cache so future scans are faster and do not fully re-query every author/series.

## CSV Columns

- Missing Book Title
- Series Name
- Series Number
- Release Date
- Author
- Content Tags
- Present
- Record Added Date
- Cover Image Path
- Book Info URL

## Notes

- Matching is intentionally permissive: this may return extra candidates rather than miss important books.
- Recommendation engine is reserved for a future version.

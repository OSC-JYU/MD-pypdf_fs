# PyPDF

## Create PDF from images

On a set of PNGs (for example, pages rendered by Poppler), choose **Create PDF from images**.
The result is one image-only PDF. The source PNGs are kept; text and links from the original
PDF are not restored. This task requires shared disk storage. Each page is written to disk
before the next image is read.

Leave **Pages** empty for all images, or enter a range such as `1-5,8,10-`. Images are ordered
by their page numbers: PyPDF uses page metadata first, then numbered filenames like
`001.png` or `page_003.png`. If an image has no number, its position in the input set is
used. Missing page numbers are not renumbered, and a range that matches no images is an error.

## Join PDF

On a set of PDF pages, choose **Join PDF** to make one PDF per original document, ordered by
page number. The task keeps the input pages. It cannot restore missing pages or produce an
exact copy of the original file. This task requires shared disk storage.

PyPDF splits imported PDFs automatically; there is no manual split task. The destination set
shows progress. Once all pages are saved, MessyDesk deletes the original file but keeps its
lineage record.

## Why pages

Many crunchers handle one page at a time, and large PDFs are slow and memory-hungry to process as
a whole. With pages you can also pick just the pages you need, run a cruncher on a set of pages,
and see results page by page.

Each page keeps the document's information (title, author, creation date), which **Poppler →
PDF info** shows.

## What to use next

| To get | Use |
|---|---|
| The text of a page (digital PDFs) | **Poppler → Extract text from PDF** |
| A page as an image (for OCR, viewing) | **Poppler → Render PDF as images** |
| The images embedded in a page | **Poppler → Extract images from PDF** |
| Title, author, dates, page size | **Poppler → PDF info** |
| Text of scanned pages | render them as images, then **Tesseract** or another OCR cruncher |

## When something goes wrong

- If some pages cannot be split (a damaged page), the others are split and the process says which
  pages are missing and why.
- If no page can be split, the job fails and shows the reason. Try repairing the PDF (e.g. by
  printing it to a new PDF) and split it again.
- PDFs with junk before the start of the file (common in downloads) are repaired automatically.

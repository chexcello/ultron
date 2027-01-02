# Deep Research

Deep Research searches the web, reads a bounded set of sources concurrently, and streams a cited Markdown report into ULTRON's local research library. After the report is saved and verified, the selected main model makes a second pass to build a standalone HTML website from that report.

## Run and follow progress

1. Enter a research question in **Deep Research**. Web search must be enabled in Settings.
2. ULTRON runs two complementary searches concurrently, deduplicates common tracking and fragment variants, and reads up to five source pages concurrently. Search snippets are retained when a page cannot be fetched.
3. The selected model streams a report with citations and uncertainty notes. ULTRON appends the source bibliography and saves/verifies the report before starting the website build.
4. The model then creates one HTML file with inline styling and local assets. The reader shows build progress and, when the saved site is ready, an **Open website** button.

The report remains saved if website generation fails or is stopped. Use **Build website** to retry. Search, page fetching, report writing, and site building can fail independently; a failed stage is shown rather than reported as complete.

## Open, edit, and export

- Saved reports reopen from the library or `/research?report=<id>`.
- **Open website** serves the saved HTML as a standalone page. A restrictive browser sandbox allows inline scripts for local interaction but blocks network requests, remote assets, forms, and embedded documents.
- **Edit website** opens the HTML source editor. Saves are validated, committed, and read back before ULTRON confirms them.
- **HTML** downloads the standalone site. **Markdown** and **DOCX** export the cited research report. **PDF / Print** uses the browser's print dialog.
- **Edit copy** creates a Markdown document in the Document Editor; it does not change the report.
- Older saved reports without a website can use **Build website**.
- Editing the underlying report through workspace tools clears its derived website so ULTRON cannot reopen a stale version; build the site again after the report changes.

The generated site is a single local HTML document, not a hosted application. Its layout, navigation, tables, inline SVG/CSS visuals, and any small interactions depend on the selected model's output. Charts are requested only when supported by report data. Review important claims against the linked sources; source collection and citation preservation do not constitute an independent automated fact-check.

## Performance and limits

Web searches and source reads run in parallel, and report text streams while the model writes it. Website generation is an additional model pass and therefore adds end-to-end time after the report is saved. The default model context remains 16K tokens. The website is limited to 500,000 characters, must include a complete document, responsive viewport, title, navigation, main content, sections, and the report's source links. ULTRON adds a missing semantic main wrapper, section navigation, or verified source links when possible, and retries one invalid model draft.

### Measured on this machine (2027-01-02)

Host: 4-core Intel Core i5-2320, 16 GiB RAM, no dedicated GPU (Linux), Ollama local model `qwen3.5:2b`.

| Measurement | Result |
|---|---|
| Warm chat TTFT (`qwen3.5:2b`, 4K ctx, short prompt) | ~60 ms median (3 samples: 60.1/61.8/59.3 ms) |
| Same prompt, 16K ctx (default) | ~3705 ms TTFT (cold context-size load on this sample) |
| Routing gate (500 prompt checks, in-process) | 2.91 ms median / 3.05 ms p95 |
| Research URL dedupe (1000 URLs) | 16.54 ms median, 1000 -> 3 unique URLs |
| Research website validation/repair pass | 1.10 ms median / 1.21 ms p95 |
| Workspace search fallback (200 rows/item tables, LIKE path) | 2.22 ms median / 2.38 ms p95 |

Live Deep Research sample (same host/model, 16K context): 6.1 s to first report token, 140.2 s end-to-end (web search + source reads + report synthesis + website generation). ULTRON test process peaked at 70.7 MiB RSS; Ollama reported the loaded model at ~2.43 GiB. System-available memory moved from 8.2 GiB to 7.6 GiB during the run (not an isolated peak). This is a single sample, not a hardware-comparative benchmark.

These numbers are real measurements from this machine, but they are not a controlled before/after regression suite and not a guarantee for 8–12 GiB machines. The default 16K context is kept for quality; smaller context can be faster for short prompts but may reduce quality for long/research tasks.

Automated tests use mocked web and model responses to verify persistence, retry, reopening, editing, export, citation preservation, and sandbox headers. They do not establish live-model output quality or performance across hardware.

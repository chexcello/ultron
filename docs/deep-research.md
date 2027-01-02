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

Web searches and source reads run in parallel, and report text streams while the model writes it. Website generation is an additional model pass and therefore adds end-to-end time after the report is saved. The default model context remains 16K tokens. The website is limited to 500,000 characters, must include a complete document, responsive viewport, title, navigation, main content, sections, and the report's source links. ULTRON adds a missing semantic main wrapper, section navigation, or verified source links when possible, retries one invalid model draft, and applies a consistent baseline for page margins, text rhythm, and section spacing without replacing the site's chosen theme.

### Measured on this machine (2027-01-02)

Host: 4-core Intel Core i5-2320, 16 GiB RAM, AMD Radeon RX 570 Series available through Vulkan (Linux), Ollama local model `qwen3.5:2b`.

| Measurement | Result |
|---|---|
| Warm chat TTFT (`qwen3.5:2b`, 4K ctx, short prompt) | ~60 ms median (3 samples: 60.1/61.8/59.3 ms) |
| Same prompt, 16K ctx (default) | ~3705 ms TTFT (cold context-size load on this sample) |
| Routing gate (500 prompt checks, in-process) | 2.91 ms median / 3.05 ms p95 |
| Research URL dedupe (1000 URLs) | 16.54 ms median, 1000 -> 3 unique URLs |
| Research website validation/repair pass | 1.10 ms median / 1.21 ms p95 |
| Workspace search fallback (200 rows/item tables, LIKE path) | 2.22 ms median / 2.38 ms p95 |

Additional live chat/router sample on the same host (`benchmarks/tool_router_benchmark.py --live --repeat 1`, 2027-01-02): warm `qwen3.5:2b` chat at the default 16K context measured 85 ms median TTFT and 2.14 s median full response across five short prompts. The router measured 641 ms p50 across 12 plans; a cold route took 3.52 s, while an identical cached route took 0.08 ms. Tool selection and stub execution succeeded for all 10 benchmark tasks (one run only). A separate code-path regression fix reduced workspace-context retrieval from two passes to one per context-enabled chat and direct workspace listing reads from two to one; these are operation counts, not a measured latency delta.

Live Deep Research sample (same host/model, 16K context): 6.1 s to first report token, 140.2 s end-to-end (web search + source reads + report synthesis + website generation). ULTRON test process peaked at 70.7 MiB RSS; Ollama reported the loaded model at ~2.43 GiB. System-available memory moved from 8.2 GiB to 7.6 GiB during the run (not an isolated peak). This is a single sample, not a hardware-comparative benchmark.

These numbers are real measurements from this machine, but they are not a controlled before/after regression suite and not a guarantee for 8–12 GiB machines. The chat/router sample is one run and has no paired pre-change latency baseline. The default 16K context is kept for quality; smaller context can be faster for short prompts but may reduce quality for long/research tasks.

Phase 2 local subsystem samples on the same host: SD-Turbo at 512×512/four steps on Vulkan took 11.3 s end-to-end, with the first sampling progress at 7.8 s (model loading completed first); the output was 548 KB. This is one cold sample, not a paired benchmark. A silent one-second WAV with Whisper base took 3.00/2.76 s with immediate unload and 2.63/2.09 s with a 60-second keep-alive override; no speech was present, so these runs measure startup/processing only, not transcription accuracy. After enabling the small-model default keep-alive, a separate run took 2.21 s cold and 1.63 s warm; process RSS was 301/307 MiB after each run (observed, not peak), with the model retained between runs.

The earlier 59.8 s Vision and 17.3 s OCR results were isolated first-use samples, not steady-state image inference; those runs did not capture model-load and inference timings separately. In a later warm run on the same host, Qwen3.5:2b read a generated 512×512 text image exactly in 1.20 s total (0.93 s to first token); at 256×256 it returned the same text in 0.69 s (0.43 s to first token). Warm MiniCPM OCR read the 512×512 image in 2.31 s; its initial cold call in that sequence took 5.93 s, while Ollama reported only 1 ms model-load time on the warm repeat. PyMuPDF preprocessing took 3–13 ms, so it was not the cause of the earlier long waits. The image was a clean synthetic text sample, not a general OCR/vision quality benchmark. Vision now begins warming the shared model as soon as an image is selected; image imports start warming OCR while the upload proceeds. This overlaps cold-load work with image preparation or upload without changing model, context size, or image detail. These timings do not establish quality across real-world images. There is no TTS subsystem in this repository.

Automated tests use mocked web and model responses to verify persistence, retry, reopening, editing, export, citation preservation, and sandbox headers. They do not establish live-model output quality or performance across hardware.

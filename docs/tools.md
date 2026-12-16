# Downloader and dataset tools

[Back to README](../README.md)

## Optional tools

### Image downloader

Download searches use a compact table suitable for thousands of rows. Double-click
a cell to edit its source, search tags, or target directly in the table.
Use **Search queue** to manage searches and **Filters & captioning** to set the
shared blacklist and automatic caption batches. Each search needs a positive
**Target image count**: the desired total of matching images in images/ and done/.
Changes are saved with the downloader settings. Use Ctrl or Shift to select
multiple rows, then **Remove selected** (or Delete) to remove them.

Download and Copy / move are owned windows of the captioning GUI. Opening either
tool again brings its existing window forward. Closing the captioning GUI stops
active work and waits for its tool windows to close. Launching a tool directly
also opens its owning captioning GUI.
Copy / move waits until downloads and captioning finish. Manual captioning also
waits for downloads to finish; automatic batch captioning can run alongside them.

To download and caption simultaneously, keep the captioning GUI open and choose
its caption options. In the downloader, enable **Caption downloaded images automatically** and set
**Images per batch** (default: 50). Completed downloads appear in the captioning
GUI's **Queue** tab. Each batch runs through all steps while downloads continue.
The final smaller batch is queued when downloads finish or stop.

Settings and detailed progress stay in the captioning GUI. Each batch uses the
current GUI options when it starts, including on retry. **Pause queue** lets the active
batch finish; **Stop** stops the active captioning batch. Use **Retry selected**
and **Resume queue** for stopped or failed batches. Cancelling a waiting batch returns its images and companion files to `images/`,
then removes its folder and queue record. Completed batches are also cleaned up. Queued requests survive closing the GUIs; interrupted active
batches appear as stopped when the captioning GUI reopens.
If the downloader exits unexpectedly, its completed images are recovered as a
stopped batch in Queue. Select that batch and retry it; partial downloads are
excluded. Queued captioning waits until the captioning setup check succeeds.

Start the captioning GUI with `GUI.cmd` on Windows or `bash GUI.sh` on Linux,
then select **Open image downloader** in **2. Download images (optional)**.
The downloader opens in a separate window with no viewer and does not require
Ollama. No separate downloader launcher is needed. On Windows, `GUI.cmd`
launches `data/GUI.pyw` using the installed Python environment.

1. Add a row for each search and choose **Danbooru** or **Gelbooru**.
2. Enter one positive character/tag, optionally with rating and score filters,
   such as `character_a rating:general score:>=5 order:score` on Danbooru.
3. Set a positive **Target image count**. Existing matching images reduce the gap;
   blacklisted posts, duplicates and failed downloads do not consume the target.
4. Optionally enter a **Tag blacklist**, such as `tall_image watermark comic`.
   Use spaces, just like search tags. Keep underscores within tags:
   `tall_image` matches that tag; `tall image` does not. Any matching blacklist
   tag skips the image. Matching uses whole tags and ignores letter case and
   extra spaces. The blacklist applies to every row; leave it blank to allow
   all other tags; `animated` is always excluded. Older saved comma-separated blacklists are converted on reopening.
5. Select **Start downloads**. Rows run sequentially. **Stop** cancels the queue;
   an active network request may need to return first. Closing the window
   waits for cancellation and cleanup.

Original image files are saved in `images/` as `<md5>.<original extension>`.
Each download also saves `<md5>.txt` and `<md5>.csv` using the captioner's
existing tag writer: categorized tags, readable spaces instead of underscores,
safety/quality tags, and CSV source metadata. Gelbooru categories use the shared
tag cache and API. Existing nonempty TXT files are preserved; skipped images
are not modified. CSV metadata is enriched using the same rules as the captioner,
preserving existing nonempty fields.

The downloader remembers all rows and the blacklist when starting downloads
or closing the window, and restores them on reopening. Settings are stored
locally in `data/caches/downloader_settings.json`; reopening never starts
downloads automatically.

The log shows search pages, post IDs, original filenames, tag-file preparation,
and reasons for skips (including the matching blacklist tags or existing MD5
images). It also explains download failures and when the target is reached.
Each row ends with downloaded, skipped, blacklisted, unavailable, and failed counts.

Matching MD5 image filenames anywhere in `images/` or `done/` (including subfolders
and converted images with a different extension) are skipped. Downloaded files
are verified against the site's MD5 before publication; partial files are removed.
Tag files are prepared separately before publication, so cancellation during tag
preparation does not leave TXT/CSV files without an image. Failed image publication
rolls back changes to tag files. The completion status reports errors explicitly.
Existing images are never overwritten. API credentials use the existing
`DANBOORU_LOGIN` / `DANBOORU_API_KEY` and `GELBOORU_USER_ID` /
`GELBOORU_API_KEY` settings in `config.txt`. Site search and account limits apply.

#### Missing characters

Use the downloader's **Missing characters** tab to find Danbooru character tags
created on or after a date (UTC). Set the minimum total Danbooru post count,
the target images per character for **General**, **Sensitive**, **Questionable**,
and **Explicit**, and either **Absent only** or **Below target**. A target of `0`
skips that rating. Discovery adds separate rows for every underfilled rating.

##### Official art and rating counts

The optional **Add official art row** setting (off by default, target `10`) adds one Danbooru
row per underfilled character with `official_art` and no rating restriction,
regardless of the selected download sources. Only images tagged with both the
character and `official_art` count toward this target; these images can also count
toward their rating targets. This row sorts by score without applying the minimum score filter.
Each rating is counted independently using the dataset's safety tags: `safe`,
`sensitive`, `nsfw` without `explicit`, and `explicit`, respectively. Images
without safety tags do not count toward a rating target.
Duplicate MD5s with conflicting safety tags count only toward the most
restrictive recorded rating (Explicit, Questionable, Sensitive, then General).

**Absent only** means the character is entirely absent; **Below target** also fills missing ratings
for characters already in the dataset.

##### Scores and existing images

Enter an optional **Minimum score** number: `5` adds `score:>=5` to every generated
rating search. Leave it blank for no score restriction. It filters downloads; the
minimum post count and existing dataset count still consider all images.
Counts use unique MD5 images in `images/` and `done/`, including queued batches.
Source `.txt` files provide matching tags; if missing or empty, target counting uses the
image's `.tag` file instead.

##### Adding and exporting searches

Choose Danbooru, Gelbooru, or both as download sources; character discovery always uses Danbooru.
Click **Find and add missing characters** to append searches without starting
downloads. Existing searches are retained and duplicates are skipped.
**Add character** opens a text field for one tag and adds its rating rows using
the current sources, targets, minimum score, and optional official-art row.
Manual additions bypass discovery date, minimum-post, and variant filters.
Duplicate searches are skipped, matching images already in the dataset count
toward download targets, and the last discovery export remains available.
Rerunning discovery updates targets on matching eligible searches it generated. Editing a search
manually keeps its custom target on subsequent discovery runs.
Both sources use the same target for each rating, so Gelbooru fills any remaining gap. Review the
search queue before starting downloads. Discovery settings are remembered,
and **Export last results as JSON** saves the eligible character list.
**Export character tags as TXT** saves all discovered names once, comma-separated,
for example `classic_sombra, beauty_(nikke)`.

##### Dates, tag history and variants

Tag creation dates describe when the tag was added to Danbooru, not when a
character debuted or when its first image was posted.

**Oldest image on/after** adds an optional second cutoff (UTC, inclusive).
The downloader checks the creation date of the lowest-ID accessible post
(`order:id_asc limit:1`). It ignores score, rating, and blacklist filters and
includes deleted posts when available. Inaccessible posts can affect the result.
If no post is accessible, the character is skipped. Leave this field blank to
disable the check.

Character discovery always checks tag name/category history. It checks the earliest available version for the tag ID and skips
only history strictly before the cutoff; changes within the date range remain
eligible. Missing history does not exclude a tag. This adds an API lookup per
eligible candidate and does not trace aliases to separate replacement tag IDs.

Optionally enable **Exclude likely outfit/variant tags (character implications)**.
It skips a candidate only when an active implication points to another tag
verified as Character category. This is not definitive: missing implications can
let variants through, and umbrella character identities can cause false exclusions.
No implication does not prove that a tag is a main character tag. The option is
off by default and its setting is saved. It affects future discovery results,
not searches already in the queue.

##### Discovery errors and retries

Danbooru requests retry temporary HTTP 429, 500, 502, 503, and 504 responses
up to four times with increasing waits. Discovery displays retry progress;
**Cancel search** interrupts the waiting period. Persistent discovery errors leave the
search queue unchanged. The activity log preserves discovery steps and retries;
failures name the last step to help identify the affected request.
HTTP 500 indicates a server error; HTTP 429 indicates
a rate-limit response.

### Dataset manager

Click **Open dataset manager** in **2. Download images (optional)** to browse
the tags in your datasets. The folder list presets `done/` and `images/`, both
selected. Click folders to toggle inclusion, and use **Add folderâ€¦** to include
more datasets. Scanning starts only when you click **Scan selected**, and
**Cancel scan** stops it while keeping previous results. Each scanned folder
gets its own count column and can be chosen in the count scope filter.
**Save settings** remembers the folder list, selections and filters; settings
also save when scanning or closing. They stay local in
`data/caches/dataset_manager_settings.json`.
You can choose other folders, filter tags by
category and image count, preview matching images and TXT files, and export
the filtered statistics as CSV. Categories come from the local Danbooru and
Gelbooru caches; missing classifications appear as Unknown. Scanning does not
modify images, tag files, or caches. Reopening the manager focuses its existing
window, and closing the captioner closes the manager too.

Select one or more tags (Ctrl-click or Shift-click) and click **Download moreâ€¦**
to add a pair of downloader rows for each tag: a Danbooru row with `order:score`
and a Gelbooru row with `sort:score`, with automatic captioning enabled.
Both rows share gap progress, so the second source fills only the remaining gap.
Set **Target image count** independently for each row to the desired total
number of matching images across `images/` and `done/`, then start downloads. Gap filling uses
one positive tag per row and counts matching image/TXT pairs in `images/` and `done/`. Copies sharing an MD5 filename count only once.
It downloads the difference; duplicates, blacklisted
posts, and failed downloads do not consume the gap. It stops when enough new
images have downloaded, search results run out, or you click Stop. Pending
downloads count toward the target before captioning. Rerun gap filling after
captioning if images failed or went to review.

The combined dataset counts each image once, including when selected folders
overlap. Each dataset column counts membership in its own folder. Caption
variants such as `.long.txt` and `.short.txt`, comment lines, and VLTagger
metadata are excluded from tag statistics.

### Copy or move images by tags

The helper searches the selected file extension for tags (default `.txt`) and
keeps matching images and sidecar files together. Enter another extension, such
as `.tag` or `.combined`, to search those files instead.
Click **Copy / move by tags** in the captioning GUI's **3. Add images** box.

Caption files, layout `.json`, `.review.json`, metadata `.csv`, and intermediate
`.toriiOutput` sidecars travel with the matching image.
Each complete set is copied and checked before move cleanup removes any source
files. If a transfer stops midway, retry with the same source and destination
folders to recover it, even if its selected caption has already moved.
Keep any `.vlcaptioner-transfer-*` folders in the destination until recovery
finishes. Existing destination files are skipped.

### Export captions as a ZIP

Run `scripts/2_createZipFile.bat` on Windows or
`bash scripts/6_createZipFile.sh` on Linux. This creates
`naturalLanguage_files.zip` from the `.short`, `.long`, `.tag`, `.combined`,
and `.txt` files in `done/`. Images are not included.

### Run without the GUI

Windows:

```powershell
.\data\env\Scripts\python.exe data/pipeline_runner.py --skip-wd14
```

Linux:

```bash
data/env/bin/python data/pipeline_runner.py --skip-wd14
```

`--skip-wd14` skips only the high-confidence missing-tag pass for images with
existing text files. Images still without text files after Danbooru are tagged
either way. Omit it to also update existing tag files. Use
`--overwrite-danbooru-txt` to refresh
source tags or `--overwrite-caption-cache` to bypass cached captions when
generating. Use `--overwrite-caption-files` to replace existing
`.long` and `.short` files.

The CLI reserves the same operation locks as the GUI for the entire run. If
captioning, a file transfer, or downloading is already active, it exits with
code `1` and explains which operation must finish first.

Refinement cache matching uses the image contents, output kind, model, and prompt.
Moving or renaming an unchanged image does not invalidate its cached output.
Artist prefixes added to saved captions, line-ending differences, and extra blank
lines left by Torii thinking-header removal do not cause fresh generation.
Compatible entries from older cache keys remain readable without deleting them.
Changes to scene information, caption instructions, thinking mode, or the layout
coordinate recipe still require a matching entry or new generation. The log shows
`Cache hit`, `Cache miss`, or `Cache bypass` for each requested output.
Caption references preserve literal spacing, line breaks, Unicode spelling, and
visible words such as `END_CAPTION`. Cache hits also check the stored inputs so
older keys that discarded these differences cannot return a stale result.
With an explicit model name, the refiner checks model availability only when a
cache miss or bypass needs inference. Cached outputs can be restored without a
model check. `OLLAMA_MODEL=auto` still queries Ollama to identify the model.

Tag lookup searches Danbooru first, then Gelbooru when no matching post is found.
Both use the MD5 in the image filename. Gelbooru results retain tag categories,
rating, score, post ID, and original source URL; the CSV `source` is `gelbooru`.
The optional year tag uses the matched post's upload year and is omitted when
the source has no usable date. The pipeline does not generate aesthetic score
tags such as `score_1` through `score_9`; post scores only determine quality
labels such as `good quality`.

Quality thresholds depend on the post rating. For general and sensitive posts,
scores above 130 receive `masterpiece`; for questionable and explicit posts,
scores above 230 receive it. The remaining quality ranges are scaled in the
same proportion. `best quality` starts at 71 for general/sensitive posts and
125 for questionable/explicit posts; `good quality` starts at 36 and 63,
respectively. Unknown ratings use the questionable/explicit thresholds.
Existing TXT files are still skipped unless `--overwrite-danbooru-txt` is used.
The standalone refresh script also uses this fallback.
If Gelbooru requires authentication, add `GELBOORU_USER_ID` and `GELBOORU_API_KEY`
from your Gelbooru account options to `config.txt` (see `config.example.txt`).
API failures are reported and do not write partial Gelbooru metadata.
Gelbooru tag types persist between runs in
`data/caches/gelbooru_tag_categories.sqlite3`, using the existing SQLite cache
implementation. Only uncached types are requested; Danbooru's cache stays separate
because the sites can classify the same tag differently.
New installations copy the bundled `gelbooru_tag_categories.seed.sqlite3` into
the writable cache on first use. Later tag-type updates stay local.

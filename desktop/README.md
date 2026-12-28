# CardWatch

Windows desktop app that watches a screen region — a Whatnot live auction in Chrome, for example — and prices the Pokémon card in frame.

It does not scrape Collectr. The free default price is the TCGPlayer market snapshot from [pokemontcg.io](https://pokemontcg.io), with [TCGdex](https://tcgdex.dev) as a second free snapshot of that same market when the first one has no number. Collectr is an optional extra, and only through the official partner API once you set a key. Graded prices are shown only when that API returns one. Otherwise the panel says **No graded price available**.

## Install

Windows 10 or 11.

1. Download `CardWatch.exe` from the GitHub Actions artifact on this pull request, or from the release created by a `desktop-v*` tag (see below).
2. Double-click it. Windows SmartScreen may warn because the exe is unsigned. Choose **More info → Run anyway** if you trust this build.
3. The first launch asks you to download the card catalog. That pulls official art, builds a local fingerprint file, and stores it in `%APPDATA%\CardWatch\catalog.sqlite`. Each set is saved as soon as it is listed, and each fingerprint is saved as soon as it is hashed. Closing the app or a failed set does not wipe the file. **Download catalog** again to continue. A set with no cards is skipped and named in the status line. The status line names the set while listing and the card while fingerprinting. A readable card name limits the match to that Pokémon, so a clear Sylveon is not left on the previous card. A lock still requires the printing to be ahead of the alternatives. A measured run listed all 177 English sets (20,769 cards) in 2.2 seconds and fingerprinted 200 images in 4.8 seconds at 8 at a time, which projects about 8 to 10 minutes for the full fingerprint file if that rate holds. Matching can start when fingerprinting finishes. Market prices keep filling in after that.
4. **Select region**, drag a rectangle around the video (not the whole browser if you can avoid the chat), then **Start watching**.

**Recent sets only** indexes Base, Jungle, Fossil, Base Set 2, and the Scarlet & Violet blocks so you can try it before the full catalog finishes. **Download catalog** walks every English set.

A log is written to `%APPDATA%\CardWatch\cardwatch.log`.

### Build it yourself

From the repo root, on a Windows machine with Python 3.12:

```powershell
powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1
```

The script installs the Python packages, Tesseract OCR (via Chocolatey if it is missing), runs the tests, and writes `desktop\dist\CardWatch.exe`.

GitHub Actions does the same on `windows-latest` (`.github/workflows/windows-desktop.yml`). Every pull request uploads `CardWatch.exe` as the `CardWatch-windows` artifact. Pushing a tag named `desktop-v1.0.2` (any `desktop-v*` tag) also attaches that exe to a GitHub release. The workflow refuses to upload the exe unless `CardWatch.exe --selftest` exits 0. That flag imports every module and is what catches a broken frozen entry point.

The app runs from source on Windows or Linux while you are developing it:

```bash
cd desktop
python -m pip install -r requirements.txt
# Tesseract is optional. Without it, matching is visual only.
python -m cardwatch
python -m cardwatch --self-check
python -m cardwatch --sync --sets base1,sv3pt5
```

## Use it on a live stream

1. Put the auction video on screen. The card should be mostly visible, not a sliver at the edge.
2. **Select region** and drag around the video. The overlay covers every monitor, including one placed left of the primary. **Select window** (Windows only) grabs a whole window, which is useful when the video is the window. After updating from 1.2.1, select the region once more: 1.2.2 stores physical pixels so the grab matches the box on a mixed-DPI desktop.
3. **Start watching**, or press **F9**. On Windows, F8, F9, and F10 are global, so they work while Chrome is focused.
4. When the same card stays confident for about half a second to a second, the side panel locks it: name, set, number, image, and price. The card art is scaled to fit with the name underneath it, not drawn on top of the picture. Candidates sit under the preview, each with a thumbnail, name, set, number, and confidence. The window opens at 1280×800 (or smaller, if the screen is smaller) and remembers its size and the splitter.
5. **F8** grabs one frame, runs OCR as well, and freezes the picture so you can read the price while the host moves on. **Resume live** continues. Freeze still works after a manual pick.
6. The top card is shown with its price right away. The banner says **Matched** in green, or **Best guess** in amber when the read is weaker. Other printings stay in the list. Press **1** through **9** or click a row to pin one. The highlight does not jump to a different printing until the new one leads for several frames. A blurry frame is ignored. **Unlock** or **F10** returns to automatic detection. The pin also releases when the Pokémon name changes. The banner lists which of name, number, set, and image agreed.

### Price controls

| Control | What changes |
| --- | --- |
| Set / printing | Another catalog row with the same name (Base vs Base Set 2, for example). |
| Variant | Holo, reverse holo, 1st edition, and the other finishes. The TCGPlayer row is that printing's market price only. A reverse holo never borrows the holo number. |
| Grade | Raw uses the market price. PSA, BGS, and CGC grades say **No graded price available** unless Collectr's API returned a graded market for that product. The raw number stays underneath, labeled as a raw reference. |
| Show CAD estimate | US dollars times the Frankfurter daily USD→CAD rate, labeled as an estimate. If Frankfurter is down, CAD is omitted rather than filled with a made-up rate. Set `USD_CAD_RATE` to override it. |

Each price line includes the source and the snapshot date.

### Collectr (optional)

Leave the key empty and the row stays **Not connected**. To turn it on, register at the [Collectr API portal](https://getcollectr.com/api) and read the [API terms](https://getcollectr.com/api-terms-and-conditions.html). Put the key in **Settings**, or in the environment as `COLLECTR_API_KEY`. If their docs use a different host or path, set `COLLECTR_API_BASE`, `COLLECTR_SEARCH_PATH`, and `COLLECTR_PRODUCT_PATH`. The app sends the key as `Authorization: Bearer` and `X-Api-Key`. It only keeps a product when the name, collector number, and set agree. It never scrapes the Collectr site or app.

### Add to the collection tracker

**Settings → Collection URL** is the existing web app (for example `https://web-production-fcdfd.up.railway.app`) and **Collection password** is that server's `COLLECTION_PASSWORD`. **Add to collection** saves the card on this PC (`%APPDATA%\CardWatch\collection.sqlite`). **Collection** opens that list, with quantity, the price captured at add time, a USD total, a CAD estimate when a rate is available, and **Export CSV**. If a collection URL and password are set, the same add is also posted to that tracker and a failure is shown. The previously used Railway host currently returns 404, so leave the URL empty unless you have a tracker that is up.

**Unlock (F10)** drops a pin or an auto lock and clears the card and the price immediately. If F10 is taken by another program, CardWatch logs the failure and also listens for **Ctrl+Shift+F10**. The keys can be changed in Settings. The label above the card says **Live**, **Auto**, or **Pinned by you**.

**Download catalog** also lists Japanese (`ja`), Traditional Chinese (`zh-tw`), and Simplified Chinese (`zh-cn`) from TCGdex. Those rows are labeled JP or CN. A Japanese or Chinese card uses its own TCGdex price (TCGPlayer USD or Cardmarket EUR). It does not borrow the English printing's price. A graded slab with no catalog row shows the label it read, for example `Read: Steelix · JP · CGC 9 — not in catalog`, and **No graded price available**.

### Keys

Settings are stored in `%APPDATA%\CardWatch\config.json` (or `~/.cardwatch/config.json`). Environment variables override the file:

| Variable | Used for |
| --- | --- |
| `POKEMONTCG_API_KEY` | Optional higher pokemontcg.io limits. |
| `COLLECTR_API_KEY` | Optional Collectr partner key. |
| `COLLECTR_API_BASE` | Default `https://api.getcollectr.com`. |
| `CARDWATCH_API_ORIGIN` | Collection tracker origin. |
| `COLLECTION_PASSWORD` | Bearer token for that tracker. |
| `USD_CAD_RATE` | Optional FX override. |
| `CARDWATCH_DATA_DIR` | Where the catalog and config live. |
| `TESSERACT_CMD` | Path to `tesseract.exe` if it is not on `PATH`. |

Do not commit the config file. `config.example.json` has empty keys.

## How recognition works

The web app hashes a short list of recent cards after OCR, which drops moving, glaring stream frames. CardWatch does four things locally:

1. **Find the card.** Saturation and edges propose a card-shaped quadrilateral (about 63×88 mm). The crop is straightened to a fixed portrait. A few center windows are tried too, and the fingerprint that lands closest to the catalog wins. A frame with no card-shaped region stays empty. If OCR misses the name, the closest catalog picture is still shown as a best guess.
2. **Fingerprint the full local catalog.** Each official scan gets a difference hash of the art, the full card, and the collector-number strip, plus a DCT hash, an illumination-normalized block of average colors, and a color histogram. Searching tens of thousands of those is an in-memory pass, well under a frame.
3. **Read the number when it helps.** Tesseract, bundled in the Windows exe, reads the name line and the `NN/NNN` number. A number only boosts a card that already looks similar, so a bad read cannot jump to an unrelated card. If the number disagrees with the visual leader and agrees with a close runner-up, the result stays uncertain.
4. **Vote across frames.** One very clear frame can lock. Otherwise two confident frames in a row lock, which is about half a second at the watch rate. A near tie stays **Not confident** with the top alternatives. Blank frames do not clear the last card and do not invent a match.

## Accuracy on stream-like frames

`desktop/scripts/eval_stream.py` downloads Base, Jungle, Base Set 2, Scarlet & Violet, and 151 (761 cards in that run, including the Base and Base Set 2 Charizard reprints), then re-photographs real card art as a 720p frame: random size, tilt, perspective, glare, motion blur, and JPEG. `eval-report.json` is that run.

| | Frames | Top guess correct | Auto-locked, and correct | Auto-locked, and wrong |
| --- | --- | --- | --- | --- |
| Mild (small tilt, light glare) | 32 | 30 (94%) | 25 | 0 |
| Hard (bigger tilt, glare, motion blur, crop) | 32 | 25 (78%) | 7 | 0 |
| Both | 64 | 55 (86%) | 32 | 0 |

Blank frames auto-locked: 0. Four mild frames in a row locked the right card on 8/8 cards. Base Charizard (`base1-4`) and Base Set 2 Charizard (`base4-4`) each locked on the mild frame, with the other printing as the runner-up, and stayed uncertain rather than swapping on the hard frame.

The four hard frames whose top guess was wrong were all marked **Not confident** (about 8–20%) and the right card was still second in the list. They were not locked. Five other misses were refusals (`no card`) instead of a guess.

```bash
cd desktop
python scripts/eval_stream.py
```

`python -m cardwatch --self-check` is the offline version of the same pipeline on painted cards. It must not auto-lock a wrong card or a blank frame. The unit tests cover that, plus variant prices (a reverse holo does not borrow a holo price) and the grade panel.

## Limitations

- The catalog is the English pokemontcg.io set list. Japanese cards are not indexed, so they will not lock.
- The accuracy run uses official art placed into a fake stream (glare, blur, tilt, scale, JPEG). It is not a recording of Whatnot. A card that is mostly off-screen, inside a slab with a busy label, or under a hand will often stay uncertain on purpose.
- There is no free graded-price feed in this app. PSA / BGS / CGC show **No graded price available** unless your Collectr key returns a graded market. Raw NM/LP/MP are not separate prices; the market number is the raw printing.
- The first full catalog download is a lot of small images (TCGdex WebP when the set and number line up, otherwise the pokemontcg.io PNG). It can take a while. It resumes.
- A set that comes back empty, or whose request fails, is logged and skipped. The cards already saved stay in `%APPDATA%\CardWatch\catalog.sqlite`. Run **Download catalog** again to continue. Prices for cards listed from TCGdex are filled from pokemontcg.io in the background, and again when the card is on screen if that snapshot was missing. The line shows which source and which date.
- Screen capture cannot see DRM-black frames. Browser video such as Whatnot is normally visible to a region grab.
- Each selection and F8 scan writes the grabbed pixels to `%APPDATA%\CardWatch\last_capture.png` (turn this off in Settings). `cardwatch.log` records each monitor's DPI and the region in logical and physical coordinates. If a saved region is no longer on a monitor, CardWatch asks you to select it again.
- Thumbnails come from the catalog image URL (pokemontcg.io `images.small` or the TCGdex image). They download once into `%APPDATA%\CardWatch\thumbs` and are reused. A gray placeholder stays up while a thumb loads or if the image fails. The first view of a card needs a network request; later views do not.
- Unlock and Add to collection stay pinned at the bottom of the price panel. The rest of that panel scrolls. Collectr's longer "not connected" note is the tooltip on the short Collectr line, and the same text is in Settings.
- The exe is unsigned. Global hotkeys are Windows-only; on other systems F8, F9, and F10 work while the CardWatch window is focused.
- Collectr prices exist only after you bring your own official API key. This app does not scrape Collectr.

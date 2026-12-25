# reMarkable Pencil Bridge

Handwrite on your reMarkable notebooks from an iPad, using an Apple Pencil and Safari. Your writing arrives on the tablet as real ink that you can erase there.

> **Unofficial.** This project is not connected to or supported by reMarkable. It uses the community tool [rmapi](https://github.com/ddvk/rmapi), so a reMarkable update could break it. Use it at your own risk.

## How it works

```
reMarkable tablet <-> reMarkable cloud <-> Pencil Bridge <-> iPad browser
```

You run Pencil Bridge on a computer at home. It downloads a notebook, shows it in the browser, adds your Pencil strokes, and uploads it again.

## What you need

- A reMarkable tablet that syncs with the reMarkable cloud
- An iPad with an Apple Pencil
- An always-on computer at home with Docker

## Install

1. Download and start it:
   ```
   git clone https://github.com/RaviKV/remarkable-pencil-bridge
   cd remarkable-pencil-bridge
   docker compose up -d --build
   ```
2. Get a one-time code from <https://my.remarkable.com/device/browser/connect>. Then run this and enter the code:
   ```
   docker compose exec pencil-bridge rmapi account
   ```
3. Get your PIN:
   ```
   docker compose exec pencil-bridge cat /data/pin.txt
   ```
4. On the iPad, open `http://YOUR-COMPUTER-IP:8095` in Safari and enter the PIN.

## Use

1. Close the notebook on the tablet and let it sync.
2. Open the notebook on the iPad and tap **Make a copy (iPad)**. You only do this once per notebook.
3. Write with the Pencil. Scroll with a finger.
4. Tap **Save to tablet**.

From then on, use the copy on both devices. The original and the copy never merge. You can also create a notebook on the tablet with a name ending in ` (iPad)`, and write in it directly.

To use another word instead of `iPad`, change `BRIDGE_LABEL` in `docker-compose.yml`.

## Limits

- Handwritten notebooks only. PDFs and ebooks do not work.
- Three colors, two pen sizes, and undo until you save. Erase saved ink on the tablet.
- It is not live. Avoid editing the same notebook on both devices at the same time.
- Typed text is not shown.
- It has only been tried with one tablet and one iPad so far.

## Keeping your notes safe

- It only changes notebooks whose name ends in your label. Originals are never edited.
- It keeps a backup before every save, up to 100, in `/data/backups`. To copy them out: `docker compose cp pencil-bridge:/data/backups ./my-backups`
- When it saves, the cloud copy is deleted and uploaded again. If that fails halfway, use the backup.

## Security

- **Home network only.** Traffic is plain HTTP. Do not expose the port to the internet.
- Your reMarkable login, PIN and backups are stored in the `bridge-data` Docker volume. Anyone who can read that volume can reach your reMarkable files.
- To disconnect it, run `docker compose exec pencil-bridge rmapi reset`, then remove the device in your reMarkable account.

## Development

```
pip install rmscene==0.8.0
python -m unittest
```

## Credits and license

Built on [rmapi](https://github.com/ddvk/rmapi) (AGPL-3.0, downloaded during the build, not included here) and [rmscene](https://github.com/ricklupton/rmscene) (MIT). This project's own code is under the [MIT License](LICENSE).

reMarkable is a trademark of reMarkable AS. Apple Pencil, iPad and Safari are trademarks of Apple Inc.

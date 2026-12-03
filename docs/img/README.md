# Photos and screenshots

Every image here is a placeholder. Replace each one with a real photo **under the same file name**, so the links in
`README.md` and `REPORT.md` keep working. Landscape, about 1600 × 900, JPEG.

| File | Shot | Used in |
| --- | --- | --- |
| `hardware-overview.jpg` | Both Raspberry Pis, the camera and the switch in one frame, cables visible | README (top), LinkedIn |
| `control-pi.jpg` | The control Pi (A): microSD card, no USB stick | README (Hardware) |
| `edge-pi.jpg` | The edge Pi (B) with its USB boot stick | README (Hardware) |
| `camera.jpg` | The IP camera, photographed from the outside | README (Hardware) |
| `power-cut.jpg` | A hand pulling the control Pi's power plug | REPORT (Power cut), LinkedIn |
| `agent-alert-screenshot.jpg` | Phone screenshot of an `[AI] …` FYI text from the agent | REPORT (What it means), LinkedIn |
| `gatus-dashboard.jpg` | The Gatus dashboard with every check green | REPORT (The system) |

## Privacy checklist (PDPA): check every image before you commit it

- [ ] No people and no faces.
- [ ] **No camera view.** Nothing from the camera's own stream, on any screen in the shot either.
- [ ] No labels showing a MAC address, serial number or QR code (Pis, camera, router).
- [ ] No router sticker with a Wi-Fi name or password.
- [ ] Screenshots: no phone number, Telegram name or handle, IP address or hostname that isn't already in this repo.
- [ ] **Location data removed.** Phones store GPS coordinates inside photos.

To strip all metadata, including GPS, and resize in one step on the Pi:

```bash
ffmpeg -i ~/Downloads/IMG_1234.jpg -map_metadata -1 -vf scale=1600:-2 -q:v 3 -y docs/img/control-pi.jpg
```

The `-map_metadata -1` option drops all metadata, GPS included. Check that the result is the right way up. If
`exiftool` is installed, `exiftool docs/img/control-pi.jpg` should show no GPS lines.

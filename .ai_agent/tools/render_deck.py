"""Export slides of a .pptx to PNG for a visual check: PowerPoint opened read-only and without a window, nothing is saved.

    python .ai_agent/tools/render_deck.py DECK.pptx OUT_DIR [slide numbers ...]      (all slides when none are given)

Only the presentation opened here is closed; PowerPoint itself is quit only when no other presentation is open in it,
so a deck the user has open is not touched.
"""
import os
import sys

import win32com.client


def main(deck, out_dir, numbers):
    deck, out_dir = os.path.abspath(deck), os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    app = win32com.client.Dispatch("PowerPoint.Application")
    pres = app.Presentations.Open(deck, True, False, False)   # ReadOnly, Untitled, WithWindow
    try:
        for i in numbers or range(1, pres.Slides.Count + 1):
            path = os.path.join(out_dir, f"slide_{i:02d}.png")
            pres.Slides(i).Export(path, "PNG", 1600, 900)
            print(path)
    finally:
        pres.Close()
        if app.Presentations.Count == 0:
            app.Quit()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2], [int(x) for x in sys.argv[3:]])

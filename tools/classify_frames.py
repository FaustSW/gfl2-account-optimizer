"""Classify every frame in a folder and print the timeline (runs of the same screen)."""
import sys, glob, os, time, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cv2
from gfl2attach.ocr import Ocr
from gfl2attach import screens

def main(folder, step_s=0.5):
    ocr = Ocr(gpu=False)
    files = sorted(glob.glob(os.path.join(folder, "*.png")))
    runs = []
    t0 = time.time()
    for i, f in enumerate(files):
        img = cv2.imread(f)[:1080]
        sid = screens.identify(img, ocr)
        if runs and runs[-1][0] == sid.name:
            runs[-1][2] = i
        else:
            runs.append([sid.name, i, i, os.path.basename(f), sid.evidence])
    for name, a, b, f, ev in runs:
        print(f"{a*step_s:6.1f}-{b*step_s+step_s:6.1f}s  {name:22s} ({f}, {b-a+1} frames)")
        if name == "unknown":
            short = {k: v for k, v in ev.items() if v}
            print("        evidence:", {k: short[k] for k in list(short)[:8]})
    print("time per frame %.2fs" % ((time.time() - t0) / max(1, len(files))))

if __name__ == "__main__":
    main(sys.argv[1])

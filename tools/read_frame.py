"""Run the reader for a screen on one frame and print what it read."""
import sys, os, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cv2
from gfl2attach.ocr import Ocr
from gfl2attach import readers, screens

_ocr = None
def ocr():
    global _ocr
    if _ocr is None:
        _ocr = Ocr(gpu=False)
    return _ocr

def show(path):
    img = cv2.imread(path)[:1080]
    sid = screens.identify(img, ocr())
    print("==", os.path.basename(os.path.dirname(os.path.dirname(path))), os.path.basename(path), "->", sid.name)
    if sid.name == screens.CALIB:
        p = readers.read_calibration(img, ocr()); print("  ", p.summary(), "material", p.material, "problems", p.problems)
    elif sid.name == screens.BATCH_POPUP:
        p = readers.read_batch_popup(img, ocr()); print("  ", p.summary(), "problems", p.problems)
    elif sid.name == screens.BATCH_RESULTS:
        v = readers.read_results_view(img, ocr())
        for e in v.entries:
            print("   #%s total %d (%s) rows %d y=%d %s colors %s" % (e.rank, e.total, e.total_color, e.complete_rows, e.header_cy, e.cells, e.new_colors))
        print("   problems", v.problems)
    elif sid.name == screens.STOREROOM:
        p = readers.read_storeroom_panel(img, ocr()); print("  ", p.summary(), "problems", p.problems)

if __name__ == "__main__":
    for p in sys.argv[1:]:
        show(p)

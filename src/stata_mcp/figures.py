"""A matplotlib backend that hands figures to the MCP client.

plt.show() neither opens a window nor waits, and nothing is written to disk.
matplotlib imports this module by name, so it loads only when a script plots.
"""

from io import BytesIO

from matplotlib._pylab_helpers import Gcf
from matplotlib.backend_bases import FigureManagerBase as FigureManager
from matplotlib.backends.backend_agg import FigureCanvasAgg as FigureCanvas

__all__ = ["FigureCanvas", "FigureManager", "show", "take"]

KEEP = 10
_images = []
_problems = []


def show(*args, **kwargs):
    """Capture the open figures and close them, as a notebook does."""
    for manager in Gcf.get_all_fig_managers():
        image = BytesIO()
        try:
            manager.canvas.figure.savefig(image, format="png")
            _images.append(image.getvalue())
        except Exception as exc:
            _problems.append(f"[figure {manager.num} not attached: {exc}]")
    Gcf.destroy_all()
    # A loop may show thousands. Keep one more than is sent, so the client hears of it.
    del _images[: -KEEP - 1]


def take():
    """Return pictures and problems since the last call, including unshown figures."""
    show()
    result = _images[:], _problems[:]
    _images.clear()
    _problems.clear()
    return result

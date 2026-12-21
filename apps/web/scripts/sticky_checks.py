"""合成长列表，在实际滚动容器内核对表头与上方控件的间距。"""

from playwright.sync_api import Locator


def check_columns(heading: Locator) -> None:
    delta = heading.evaluate("""head => {
      const dialog = head.closest('[data-dialog-section="body"]');
      const ws = dialog || document.querySelector('#app-workspace');
      const bar = dialog ? null : ws.querySelector('.list-toolbar');
      const row = head.tagName === 'THEAD' ? head.nextElementSibling.firstElementChild
                                           : head.nextElementSibling;
      const initial = row.style.height;
      const start = ws.scrollTop;
      row.style.height = '160vh';
      ws.scrollTop += head.getBoundingClientRect().top - ws.getBoundingClientRect().top + 100;
      const delta = head.getBoundingClientRect().top -
        (bar ? bar.getBoundingClientRect().bottom : ws.getBoundingClientRect().top);
      row.style.height = initial;
      ws.scrollTop = start;
      return delta;
    }""")
    assert abs(delta) < 1, delta

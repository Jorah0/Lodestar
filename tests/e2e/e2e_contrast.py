"""Text contrast in the running page (2026-12-05 sweep): a primary button, the nav badge, your own chat bubble and the
ok pill meet WCAG AA (4.5:1) in the dark and the light theme, read from the browser's computed colours."""
import unittest

from harness import E2ETestCase

RATIO = r"""([theme, sel, html]) => {
  document.documentElement.dataset.theme = theme;
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;top:0;left:0;background:var(--panel)';
  box.innerHTML = html;
  (document.querySelector(sel.split(' ')[0] === 'nav' ? 'nav' : 'main') || document.body).appendChild(box);
  const el = box.querySelector(sel.split(' ').pop());
  const rgb = s => { const n = (s.match(/[\d.]+/g) || []).map(Number);
                     return s.startsWith('color(') ? n.slice(0, 3).map(x => x * 255) : n.slice(0, 3); };
  let bg = null;
  for (let e = el; e && !bg; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor;
    if (c && !/rgba\(0, 0, 0, 0\)|transparent/.test(c)) bg = c; }
  // a translucent tint (the pill's color-mix) is drawn over the panel colour
  const panel = rgb(getComputedStyle(box).backgroundColor);
  const a = (bg.match(/\/\s*([\d.]+)|rgba\([^)]*,\s*([\d.]+)\)/) || []).slice(1).find(x => x) ;
  const alpha = a === undefined ? 1 : +a;
  const b = rgb(bg).map((x, i) => x * alpha + panel[i] * (1 - alpha));
  const lum = c => { const v = c.map(x => { x /= 255; return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4 });
                     return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]; };
  const f = lum(rgb(getComputedStyle(el).color)), g = lum(b);
  box.remove();
  return (Math.max(f, g) + .05) / (Math.min(f, g) + .05);
}"""
CASES = {"button": (".b", '<button class="b">Save</button>'),
         "nav badge": ("nav .badge", '<span class="badge">3</span>'),
         "chat bubble": (".me", '<div class="me">hello</div>'),
         "ok pill": (".pill", '<span class="pill ok">Open</span>')}


class Contrast(E2ETestCase):
    def test_text_meets_aa_in_both_themes(self):
        for theme in ("dark", "light"):
            for name, (sel, html) in CASES.items():
                with self.subTest(theme=theme, part=name):
                    r = self.page.evaluate(RATIO, [theme, sel, html])
                    self.assertGreaterEqual(round(r, 2), 4.5, f"{name} in the {theme} theme: {r:.2f}:1")


if __name__ == "__main__":
    unittest.main()

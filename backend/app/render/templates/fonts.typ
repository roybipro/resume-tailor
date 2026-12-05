// Shared font fallback lists. Typst falls back across a font list per glyph (fallback: true),
// so Latin text keeps the template's primary font and CJK / emoji glyphs come from the first
// installed family below. Missing families are skipped silently. Order: Latin primary, then
// Noto CJK (Linux packages fonts-noto-cjk), then OS fonts (macOS, Windows), then emoji.
#let cjk-fonts = (
  "Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans CJK KR", "Noto Serif CJK SC",
  "Source Han Sans", "PingFang SC", "Hiragino Sans", "Apple SD Gothic Neo", "Microsoft YaHei",
  "Yu Gothic", "Malgun Gothic",
)
#let emoji-fonts = ("Noto Color Emoji", "Apple Color Emoji", "Segoe UI Emoji")
#let with-fallback(primary) = primary + cjk-fonts + emoji-fonts

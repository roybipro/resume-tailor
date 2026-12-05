// One-page cover letter template.
// All text comes from data.json (never interpolated into this source), so Typst markup
// characters in user or job text render literally. Strings placed in content are plain text.
#import "fonts.typ": with-fallback
#let data = json("data.json")
#let letter = data.letter

#set page(paper: data.paper, margin: (x: 1in, y: 0.9in))
#set text(font: with-fallback(("New Computer Modern",)), size: 11pt, hyphenate: false, lang: "en")
#set par(justify: false, leading: 0.6em, spacing: 1.1em)
#set document(title: if letter.name != "" { letter.name + " - Cover letter" } else { "Cover letter" })

#if letter.name != "" [
  #text(size: 16pt, weight: "bold", letter.name)
  #v(0.6em)
]

#par(letter.greeting)

#for paragraph in letter.paragraphs {
  par(paragraph.sentences.map(s => s.text).join(" "))
}

#par(letter.closing)
#if letter.signature != "" [#letter.signature]

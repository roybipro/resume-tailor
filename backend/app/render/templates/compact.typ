// Compact one-column ATS-friendly resume template: tighter spacing and smaller type for dense one-pagers.
// All user text comes from data.json (never interpolated into this source), so Typst markup
// characters in user text render literally. Strings placed in content are plain text.
#import "fonts.typ": with-fallback
#let data = json("data.json")
#let resume = data.resume
#let basics = resume.basics

#set page(
  paper: data.paper,
  margin: (x: 0.45in, y: 0.35in),
)
#set text(font: with-fallback(("New Computer Modern",)), size: 9.5pt, hyphenate: false, lang: "en")
#set par(justify: false, leading: 0.4em, spacing: 0.35em)
#set list(marker: [•], indent: 0.4em, body-indent: 0.4em, spacing: 0.22em)
#set document(title: if basics.name != "" { basics.name + " - Resume" } else { "Resume" })

#show heading.where(level: 1): it => block(above: 0.6em, below: 0.2em, sticky: true)[
  #text(size: 10.5pt, weight: "bold", it.body)
  #v(-0.5em)
  #line(length: 100%, stroke: 0.5pt)
]

#let filled(x) = x != none and x != ""

#let join-present(items, sep) = items.filter(filled).join(sep, default: "")

#let date-range(e) = {
  let start = e.at("start", default: none)
  let end = e.at("end", default: none)
  if filled(start) and filled(end) { start + " - " + end } else if filled(start) { start } else if filled(end) { end } else { "" }
}

#let bullets(e) = {
  let items = e.at("bullets", default: ())
  if items.len() > 0 {
    list(..items.map(b => b.text))
  }
}

// Header
#align(center)[
  #if filled(basics.name) [#text(size: 16pt, weight: "bold", basics.name)]
  #let contact = (
    basics.at("location", default: none),
    basics.at("email", default: none),
    basics.at("phone", default: none),
    ..basics.at("links", default: ()).map(l => l.label + ": " + l.url),
  )
  #let line-text = join-present(contact, "  |  ")
  #if line-text != "" [#linebreak() #line-text]
]

#if resume.at("summary", default: none) != none [
  = Summary
  #resume.summary.text
]

#for section in resume.sections {
  if section.entries.len() == 0 { continue }
  heading(level: 1, section.title)
  for entry in section.entries {
    if section.kind == "skills" {
      block(spacing: 0.3em)[
        #if filled(entry.title) [#text(weight: "bold", entry.title + ": ")]#entry.skills.join(", ")
      ]
    } else {
      block(breakable: false, spacing: 0.5em)[
        #let dates = date-range(entry)
        #grid(
          columns: (1fr, auto),
          text(weight: "bold", entry.title),
          dates,
        )
        #let sub = join-present((entry.at("subtitle", default: none), entry.at("location", default: none)), ", ")
        #let url = entry.at("url", default: none)
        #if sub != "" [#emph(sub)]#if sub != "" and filled(url) [  |  ]#if filled(url) [#url]#if sub != "" or filled(url) [#linebreak()]
        #if filled(entry.at("details", default: none)) [#entry.details#linebreak()]
        #if entry.skills.len() > 0 [#text(weight: "bold", "Technologies: ")#entry.skills.join(", ")]
        #bullets(entry)
      ]
    }
  }
}

---
name: obsidian-markdown
description: Create and edit Obsidian Flavored Markdown with wikilinks, embeds, callouts, properties, and other Obsidian-specific syntax. Use when working with .md files in Obsidian, or when the user mentions wikilinks, callouts, frontmatter, tags, embeds, or Obsidian notes.
---

<!-- Native pure skill (vendored from https://github.com/kepano/obsidian-skills, MIT License).
     Does not invoke run_yani.sh. Resolve references/ relative to <skill_dir>. -->

# Obsidian Flavored Markdown Skill

Create and edit valid Obsidian Flavored Markdown. Obsidian extends CommonMark and GFM with wikilinks, embeds, callouts, properties, comments, and other syntax.

Resolve `<skill_dir>` as the directory containing this `SKILL.md` file when reading reference guides.

## Workflow: Creating an Obsidian Note

1. **Add frontmatter** with properties (title, tags, aliases) at the top of the file. See `<skill_dir>/references/PROPERTIES.md` ([PROPERTIES.md](references/PROPERTIES.md)).
2. **Write content** using standard Markdown for structure, plus Obsidian-specific syntax below.
3. **Link related notes** using wikilinks (`[[Note]]`) for internal vault connections, or standard Markdown links for external URLs.
4. **Embed content** from other notes, images, or PDFs using `![[embed]]`. See `<skill_dir>/references/EMBEDS.md` ([EMBEDS.md](references/EMBEDS.md)).
5. **Add callouts** using `> [!type]` syntax. See `<skill_dir>/references/CALLOUTS.md` ([CALLOUTS.md](references/CALLOUTS.md)).
6. **Verify** the note renders cleanly in reading view.

> Use `[[wikilinks]]` for notes within the vault and `[text](url)` for external URLs only.

## Internal Links (Wikilinks)

```markdown
[[Note Name]]                          Link to note
[[Note Name|Display Text]]             Custom display text
[[Note Name#Heading]]                  Link to heading
[[Note Name#^block-id]]                Link to block
[[#Heading in same note]]              Same-note heading link
```

## Embeds

```markdown
![[Note Name]]                         Embed full note
![[Note Name#Heading]]                 Embed section
![[image.png]]                         Embed image
![[image.png|300]]                     Embed image with width
![[document.pdf#page=3]]               Embed PDF page
```

## Callouts

```markdown
> [!note]
> Basic callout.

> [!warning] Custom Title
> Callout with a custom title.

> [!faq]- Collapsed by default
> Foldable callout (- collapsed, + expanded).
```

Common types: `note`, `tip`, `warning`, `info`, `example`, `quote`, `bug`, `danger`, `success`, `failure`, `question`, `abstract`, `todo`.

## Properties (Frontmatter)

```yaml
---
title: My Note
date: 2024-01-15
tags:
  - project
  - active
aliases:
  - Alternative Name
cssclasses:
  - custom-class
---
```

## Tags, Comments, Highlights, Math, Mermaid, Footnotes

- Tags: `#tag`, `#nested/tag`
- Comments: `%%hidden%%`
- Highlights: `==Highlighted text==`
- Math: `$e^{i\pi} + 1 = 0$` and `$$...$$`
- Diagrams: fenced `mermaid` blocks
- Footnotes: `[^1]` and `[^1]: content`

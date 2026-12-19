---
name: "ScoutAgent — Editorial Recruiting"
description: "A crisp, high-precision light-mode design system for Hiring Managers screening candidates, auditing skill evidence, and drafting outreach."
---

## Overview

ScoutAgent is an evidence-first recruiting workspace built for Hiring Managers who need to evaluate candidates against a job description without guesswork or AI fluff. The interface pairs an editorial paper ground with sharp, technical 4px geometry, tabular numbers, and verifiable resume evidence quotes.

The design style is **Editorial Technical**: generous whitespace and clear typographic hierarchy keep long-form resumes, skill breakdowns, and email drafts readable, while crisp 1px borders and semantic status badges make match scores and dealbreakers scannable at a glance.

## Colors

The palette is anchored in warm paper neutrals, a rich terracotta primary for primary actions and brand emphasis, and a slate teal secondary for verified evidence and strong interview verdicts. Semantic status colors are reserved strictly for skill match states (`matched`, `partial`, `missing`) and dealbreaker alerts.

- **Primary (`#903F00` / `#B45309`):** Drives primary CTAs (Run Batch Screening, Build Role Package) and active navigation states.
- **Secondary (`#006A63`):** Signals verified resume quotes, `Strong Interview` verdicts, and `Matched` skills.
- **Tertiary / Warning (`#9A5B00`):** Reserved for `Partial` skill matches and `Human Review` verdicts.
- **Error (`#BA1A1A`):** Reserved for `Missing` skills, triggered dealbreakers, and unverified quote warnings.

```yaml
colors:
  success: "#006A63"
  on-success: "#FFFFFF"
  success-container: "#D2F4EE"
  on-success-container: "#003733"
  warning: "#925200"
  on-warning: "#FFFFFF"
  warning-container: "#FFECD6"
  on-warning-container: "#4D2800"
  light:
    primary: "#903F00"
    on-primary: "#FFFFFF"
    primary-container: "#B45309"
    on-primary-container: "#FFF1EB"
    secondary: "#006A63"
    on-secondary: "#FFFFFF"
    secondary-container: "#99EFE5"
    on-secondary-container: "#003733"
    tertiary: "#005998"
    on-tertiary: "#FFFFFF"
    tertiary-container: "#D2E4FF"
    on-tertiary-container: "#001D36"
    error: "#BA1A1A"
    on-error: "#FFFFFF"
    error-container: "#FFDAD6"
    on-error-container: "#93000A"
    background: "#FAFAF9"
    on-background: "#231914"
    surface: "#FAFAF9"
    surface-dim: "#EAE7E4"
    surface-bright: "#FFFFFF"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F5F3F0"
    surface-container: "#EFEDE9"
    surface-container-high: "#E7E4DF"
    surface-container-highest: "#DFDBD5"
    on-surface: "#231914"
    surface-variant: "#E7E4DF"
    on-surface-variant: "#564338"
    outline: "#7A6A60"
    outline-variant: "#D6CFC9"
    inverse-surface: "#3A2E28"
    inverse-on-surface: "#FFEDE5"
    inverse-primary: "#FFB68E"
  dark:
    primary: "#FFB68E"
    on-primary: "#532200"
    primary-container: "#B45309"
    on-primary-container: "#FFF1EB"
    secondary: "#80D5CB"
    on-secondary: "#003733"
    secondary-container: "#007068"
    on-secondary-container: "#9AF0E5"
    tertiary: "#9FCAFF"
    on-tertiary: "#003259"
    tertiary-container: "#0072C0"
    on-tertiary-container: "#EEF3FF"
    error: "#FFB4AB"
    on-error: "#690005"
    error-container: "#93000A"
    on-error-container: "#FFDAD6"
    background: "#1B110C"
    on-background: "#F2DFD6"
    surface: "#1B110C"
    surface-dim: "#1B110C"
    surface-bright: "#433731"
    surface-container-lowest: "#150C08"
    surface-container-low: "#231914"
    surface-container: "#281D18"
    surface-container-high: "#332822"
    surface-container-highest: "#3E322C"
    on-surface: "#F2DFD6"
    surface-variant: "#564338"
    on-surface-variant: "#DDC1B3"
    outline: "#A48C7F"
    outline-variant: "#564338"
    inverse-surface: "#F2DFD6"
    inverse-on-surface: "#3A2E28"
    inverse-primary: "#9B4500"
```

## Typography

**Plus Jakarta Sans** provides geometric authority for page titles, candidate names, and score readouts. **Instrument Sans** handles all body copy, job descriptions, and email drafts with clean legibility. **Red Hat Mono** is used for rubric weights, score percentages, verification flags, and verbatim resume quote metadata.

```yaml
typography:
  display-lg:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 40px
    fontWeight: 700
    lineHeight: 46px
    letterSpacing: -0.75px
  display-lg-mobile:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.5px
  headline-lg:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.5px
  headline-md:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 20px
    fontWeight: 600
    lineHeight: 26px
    letterSpacing: -0.25px
  title-lg:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: 0px
  body-lg:
    fontFamily: "Instrument Sans"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 23px
    letterSpacing: 0px
  body-md:
    fontFamily: "Instrument Sans"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 21px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Instrument Sans"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 19px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Instrument Sans"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0px
  label-md:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 16px
    letterSpacing: 0.25px
  label-sm:
    fontFamily: "Red Hat Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.25px
  mono-md:
    fontFamily: "Red Hat Mono"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 19px
    letterSpacing: 0px
```

## Layout & Spacing

The desktop workspace uses a **Fixed-Max-Width Single-Column Flow** (`max-w-[1160px]`, centered with `32px` page margins) anchored by a sticky top navigation bar and a sticky role context strip. A strict 4px/8px spacing scale governs all padding and gaps. Candidate cards stack vertically with generous breathing room, and secondary details (evidence quotes, interview questions, email drafts) are progressively disclosed inside the active candidate card or tabs.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 40px
  page-margin: 32px
```

## Elevation & Depth

Hierarchy relies on **Low-Contrast Outlines and Tonal Layering**, with zero heavy drop shadows. Primary surfaces sit on `#FAFAF9` (`light-surface`), cards sit on crisp `#FFFFFF` (`light-surface-container-lowest`) with `1px solid` `#D6CFC9` (`light-outline-variant`) borders, and inset evidence quote blocks use `#F5F3F0` (`light-surface-container-low`).

## Shapes

Sharp, technical **4px** corners (`rounded-DEFAULT`) define cards, inputs, buttons, and quote blocks, reinforcing precision and tabular alignment. Status pills and skill tags use `2px`–`4px` corners (`rounded-sm` / `rounded-DEFAULT`) rather than soft pills, except for small circular avatar initials (`rounded-full`).

```yaml
rounded:
  sm: 2px
  DEFAULT: 4px
  md: 6px
  lg: 8px
  full: 9999px
```

## Motion & Micro-interaction

Motion is crisp and understated. Hover and focus transitions on buttons, tabs, and candidate rows land in `100ms` (`ease-out`), while expanding a candidate card or switching between Interview Questions and Email Drafts uses `180ms` (`cubic-bezier(0.2, 0, 0, 1)`). Nothing bounces or loops.

```yaml
motion:
  state-change:
    duration: 100ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 180ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  surface-exit:
    duration: 120ms
    delay: 0ms
    timingFunction: cubic-bezier(0.3, 0, 1, 1)
```

## Voice & Content Strategy

- **Tone:** Direct, evidence-based, and analytical — never hyperbolic or salesy. Write like a senior hiring partner summarizing facts.
- **Capitalisation:** Sentence case for headings, tab labels, and button actions (`Screen candidates`, `Copy outreach draft`, `Build role package`).
- **Terminology:** Use `Role Rubric`, `Must-have`, `Nice-to-have`, `Dealbreaker`, `Blind Mode`, `Verified Quote`, `Strong Interview`, `Human Review`, and `Low Fit` consistently to match the ScoutAgent backend.
- **Button labels:** Verb-first outcomes (`Upload resumes`, `Run batch screen`, `Copy interview email`, `Regenerate role package`).
- **Numbers:** Always use `tabular-nums` for match scores (`88 / 100`), rubric weights (`70% / 30%`), and verified quote counts.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Tabs** → `@components/tabs.html` — `tabs-horizontal`, `tabs-with-icon`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`

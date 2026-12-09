# Cleaned subjects vs SoilVoc

Database `mydb`, schema `validate` (read-only). Cleaning is done in CSV only; nothing is written to the DB.

## Result

- SoilVoc concepts used by records: **823 of 1464** (786 without 'broader' links)
- Records with a SoilVoc subject: **18549 of 39899 (46.5%)**, 58.9% of the 31506 records with subjects (18262 without 'broader' links)
- Before cleaning (exact labels only): 18092 records
- Including SoilVoc terms found inside longer keywords (weaker): 840 concepts, 19486 records (48.8%)

## Keywords

- Unique keywords before cleaning: 47965
- Unique keywords after cleaning: 46204
- SoilVoc: 1409 (exact 952, synonym 48, translation 158, variant 59, mapped 147, accents 9, broader 36)
- SoilVoc but ambiguous (more than one concept): 57
- SoilVoc term inside a longer keyword (weaker link): 3188
- Proposed new SoilVoc terms: 78
- Category labels (SDG goals, OECD fields of science, HAL domains, INSPIRE themes, portal tags): 161
- Noise: 1041
- Not yet classified: 40270

## Cleaning steps applied (keyword parts)

- separators: 6026
- SoilVoc term inside keyword: 3338
- brackets: 1539
- split: 1509
- language (keyword_translations.csv): 769
- classification-code: 190
- language (SoilVoc translated labels): 183
- numbering: 150
- language/synonym (manual decision): 148
- OECD field of science: 95
- HAL domain: 92
- SDG goal: 48
- INSPIRE theme: 42
- wrapper: 38
- portal/metadata tag: 28
- project-prefix: 10
- camelcase: 4

## Not yet classified, by record language (unique keywords)

- English: 26697
- Undetermined: 9196
- Unknown: 1955
- French: 581
- Spanish: 453
- Dutch: 296
- Swedish: 197
- Portuguese: 188

## Top 40 not yet classified keywords (by records)

- and fisheries (16982)
- ecosystem (1577)
- carbon (1018)
- heavy (348)
- oryza (308)
- charcoal (303)
- soil study (295)
- individual sample (287)
- conservation of natural resources (212)
- manure (204)
- poaceae (185)
- hydrogen ion concentration (179)
- environmental restoration and remediation (177)
- field experimentation (177)
- composting (167)
- triticum (159)
- wetlands (159)
- ecosystems (158)
- mining (157)
- long term field experiment (152)
- langzeitversuch (137)
- long term field trial (136)
- long term trial (136)
- lte (134)
- specimen (134)
- langzeitfeldversuch (132)
- plant diseases (132)
- dauerfeldversuch (132)
- dauerversuch (132)
- long term soil experiment (132)
- long term fertilizer experiment (132)
- ltse (132)
- ltfe (131)
- langzeitdüngungsversuch (130)
- ddv (130)
- dfv (130)
- dauerdüngungversuch (129)
- terrestrial section (125)
- soil remediation (123)
- date (120)

## Files

- `subjects_cleaned.csv`: one row per subject part: original, cleaned, English, language, steps, status, SoilVoc concept
- `record_soilvoc.csv`: one row per record and SoilVoc concept

Language is the translation's language when one was used, otherwise the most common language of the subject's records.

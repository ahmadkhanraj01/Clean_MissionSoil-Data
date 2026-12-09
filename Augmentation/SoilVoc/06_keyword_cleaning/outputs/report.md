# Cleaned subjects vs SoilVoc

Database `mydb`, schema `validate` (read-only). Cleaning is done in CSV only; nothing is written to the DB.

## Result

- SoilVoc concepts used by records: **823 of 1464** (786 without 'broader' links)
- Records with a SoilVoc subject: **18525 of 38499 (48.1%)**, 59.0% of the 31372 records with subjects (18240 without 'broader' links)
- Before cleaning (exact labels only): 18078 records
- Including SoilVoc terms found inside longer keywords (weaker): 839 concepts, 19452 records (50.5%)

## Keywords

- Unique keywords before cleaning: 47634
- Unique keywords after cleaning: 45877
- SoilVoc: 1408 (exact 951, synonym 48, translation 158, variant 59, mapped 147, accents 9, broader 36)
- SoilVoc but ambiguous (more than one concept): 57
- SoilVoc term inside a longer keyword (weaker link): 3178
- Proposed new SoilVoc terms: 78
- Category labels (SDG goals, OECD fields of science, HAL domains, INSPIRE themes, portal tags): 162
- Noise: 1037
- Not yet classified: 39957

## Cleaning steps applied (keyword parts)

- separators: 5994
- SoilVoc term inside keyword: 3328
- brackets: 1536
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
- camelcase: 1

## Not yet classified, by record language (unique keywords)

- English: 26380
- Undetermined: 9198
- Unknown: 1963
- French: 579
- Spanish: 459
- Dutch: 294
- Swedish: 202
- Portuguese: 189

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
- field experimentation (177)
- environmental restoration and remediation (177)
- composting (167)
- wetlands (159)
- triticum (159)
- ecosystems (158)
- mining (157)
- long term field experiment (151)
- langzeitversuch (137)
- long term field trial (136)
- long term trial (136)
- lte (134)
- specimen (134)
- long term soil experiment (132)
- plant diseases (132)
- long term fertilizer experiment (132)
- ltse (132)
- langzeitfeldversuch (132)
- dauerversuch (132)
- dauerfeldversuch (132)
- ltfe (131)
- langzeitdüngungsversuch (130)
- dfv (130)
- ddv (130)
- dauerdüngungversuch (129)
- terrestrial section (125)
- soil remediation (123)
- date (120)

## Files

- `subjects_cleaned.csv`: one row per subject part: original, cleaned, English, language, steps, status, SoilVoc concept
- `record_soilvoc.csv`: one row per record and SoilVoc concept

Language is the translation's language when one was used, otherwise the most common language of the subject's records.

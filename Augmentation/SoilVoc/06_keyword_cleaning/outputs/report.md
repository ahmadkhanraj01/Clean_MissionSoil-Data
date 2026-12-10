# Cleaned subjects vs SoilVoc

Database `mydb`, schema `validate` (read-only). Cleaning is done in CSV only; nothing is written to the DB.

## Result

- SoilVoc concepts used by records: **826 of 1464** (789 without 'broader' links)
- Records with a SoilVoc subject: **18794 of 40583 (46.3%)**, 59.0% of the 31841 records with subjects (18503 without 'broader' links)
- Before cleaning (exact labels only): 18305 records
- Including SoilVoc terms found inside longer keywords (weaker): 842 concepts, 19738 records (48.6%)

## Keywords

- Unique keywords before cleaning: 48637
- Unique keywords after cleaning: 46806
- SoilVoc: 1414 (exact 956, synonym 48, translation 159, variant 59, mapped 147, accents 9, broader 36)
- SoilVoc but ambiguous (more than one concept): 57
- SoilVoc term inside a longer keyword (weaker link): 3231
- Proposed new SoilVoc terms: 78
- Category labels (SDG goals, OECD fields of science, HAL domains, INSPIRE themes, portal tags): 161
- Noise: 1073
- Not yet classified: 40792

## Cleaning steps applied (keyword parts)

- separators: 6153
- SoilVoc term inside keyword: 3382
- brackets: 1576
- split: 1533
- language (keyword_translations.csv): 797
- classification-code: 199
- language (SoilVoc translated labels): 184
- numbering: 154
- language/synonym (manual decision): 151
- OECD field of science: 95
- HAL domain: 93
- SDG goal: 48
- INSPIRE theme: 43
- wrapper: 40
- portal/metadata tag: 28
- project-prefix: 11
- camelcase: 4

## Not yet classified, by record language (unique keywords)

- English: 27091
- Undetermined: 9289
- Unknown: 1967
- French: 566
- Spanish: 464
- Dutch: 294
- Swedish: 202
- Portuguese: 191

## Top 40 not yet classified keywords (by records)

- and fisheries (17158)
- ecosystem (1619)
- carbon (1034)
- heavy (348)
- soil study (317)
- oryza (309)
- charcoal (303)
- individual sample (287)
- conservation of natural resources (214)
- manure (205)
- poaceae (188)
- hydrogen ion concentration (181)
- field experimentation (177)
- environmental restoration and remediation (177)
- composting (167)
- triticum (160)
- wetlands (160)
- ecosystems (160)
- mining (159)
- long term field experiment (152)
- langzeitversuch (137)
- long term field trial (136)
- long term trial (136)
- specimen (134)
- lte (134)
- plant diseases (132)
- langzeitfeldversuch (132)
- long term soil experiment (132)
- dauerfeldversuch (132)
- dauerversuch (132)
- long term fertilizer experiment (132)
- ltse (132)
- ltfe (131)
- dfv (130)
- ddv (130)
- langzeitdüngungsversuch (130)
- dauerdüngungversuch (129)
- soil remediation (125)
- terrestrial section (125)
- contaminant (123)

## Files

- `subjects_cleaned.csv`: one row per subject part: original, cleaned, English, language, steps, status, SoilVoc concept
- `record_soilvoc.csv`: one row per record and SoilVoc concept

Language is the translation's language when one was used, otherwise the most common language of the subject's records.

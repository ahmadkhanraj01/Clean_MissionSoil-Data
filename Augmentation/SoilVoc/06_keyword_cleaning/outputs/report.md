# Cleaned subjects vs SoilVoc

Database `msp-kh-dev`, schema `validate` (read-only). Cleaning is done in CSV only; nothing is written to the DB.

## Result

- SoilVoc concepts used by records: **824 of 1464** (787 without 'broader' links)
- Records with a SoilVoc subject: **18249 of 39008 (46.8%)**, 58.9% of the 30991 records with subjects (17965 without 'broader' links)
- Before cleaning (exact labels only): 17775 records
- Including SoilVoc terms found inside longer keywords (weaker): 839 concepts, 19161 records (49.1%)

## Keywords

- Unique keywords before cleaning: 48635
- Unique keywords after cleaning: 46789
- SoilVoc: 1408 (exact 952, synonym 48, translation 157, variant 59, mapped 147, accents 9, broader 36)
- SoilVoc but ambiguous (more than one concept): 57
- SoilVoc term inside a longer keyword (weaker link): 3215
- Proposed new SoilVoc terms: 78
- Category labels (SDG goals, OECD fields of science, HAL domains, INSPIRE themes, portal tags): 158
- Noise: 1072
- Not yet classified: 40801

## Cleaning steps applied (keyword parts)

- separators: 6147
- SoilVoc term inside keyword: 3365
- brackets: 1574
- split: 1536
- language (keyword_translations.csv): 798
- classification-code: 200
- language (SoilVoc translated labels): 182
- language/synonym (manual decision): 156
- numbering: 153
- OECD field of science: 95
- HAL domain: 92
- SDG goal: 49
- wrapper: 40
- INSPIRE theme: 39
- portal/metadata tag: 28
- project-prefix: 11
- camelcase: 6

## Not yet classified, by record language (unique keywords)

- English: 27032
- Undetermined: 9302
- Unknown: 1961
- French: 555
- Spanish: 501
- Dutch: 296
- Swedish: 202
- Portuguese: 187

## Top 40 not yet classified keywords (by records)

- and fisheries (16806)
- ecosystem (1607)
- carbon (1027)
- heavy (348)
- soil study (316)
- oryza (309)
- charcoal (304)
- individual sample (287)
- conservation of natural resources (215)
- manure (208)
- poaceae (184)
- hydrogen ion concentration (183)
- environmental restoration and remediation (178)
- composting (167)
- ecosystems (159)
- field experimentation (159)
- mining (159)
- wetlands (159)
- triticum (158)
- long term field experiment (147)
- specimen (134)
- langzeitversuch (132)
- long term trial (131)
- long term field trial (131)
- plant diseases (130)
- lte (130)
- dauerfeldversuch (128)
- long term soil experiment (128)
- dauerversuch (128)
- long term fertilizer experiment (128)
- ltse (128)
- langzeitfeldversuch (128)
- dfv (127)
- ltfe (127)
- langzeitdüngungsversuch (127)
- ddv (127)
- dauerdüngungversuch (126)
- terrestrial section (125)
- soil remediation (124)
- contaminant (120)

## Files

- `subjects_cleaned.csv`: one row per subject part: original, cleaned, English, language, steps, status, SoilVoc concept
- `record_soilvoc.csv`: one row per record and SoilVoc concept

Language is the translation's language when one was used, otherwise the most common language of the subject's records.

# Vehicle Reference gold labels

`ais-itu-r-m1371-6-table51.csv` is a manually transcribed, pinned codebook for
all 99 AIS ship type identifiers in Table 51 of Recommendation ITU-R
M.1371-6 (02/2026). The transcription was checked against the official ITU PDF,
Table 51, pages 111–115. Codes are represented with two digits; category
headings are retained for validating the SKOS broader concept.

This gold set is independent of the project parser and its generated Parquet
snapshot: the CSV was transcribed from the published PDF rather than generated
from `foundry/reference_sources/ais_types.py`. It uses the same ITU authority
and edition, so it tests source parsing, normalization, and code-to-concept
mapping. It does not independently validate the correctness of a vessel's
reported AIS code or estimate global vessel classification accuracy.

ITU defines AIS ship type values 1–99 in Table 51. Value 0 is defined separately
as “not available or no ship” in the AIS field description and is therefore not
included in this Table 51 gold set. The table also marks reserved values; those
remain valid codebook entries with their official labels.

Sources:

- [Recommendation ITU-R M.1371-6 (02/2026), official record](https://www.itu.int/rec/R-REC-M.1371-6-202602-I/en)
- [Recommendation PDF, Table 51](https://www.itu.int/dms_pubrec/itu-r/rec/m/R-REC-M.1371-6-202602-I%21%21PDF-E.pdf)

# Vehicle Reference CQ fixture

This offline fixture combines pinned source records with explicitly synthetic
test mutations. The source snapshots are described and hashed in
`sources.json`. Tests use only the committed files in this directory.

## Source records

- `wikidata.json` contains selected statements for the listed QIDs. Each record
  keeps its Wikidata revision, statement identifier and available references.
  Wikidata structured data is CC0.
- `ais.csv` contains AIS type codes 70 and 80 with project-written short labels
  based on ITU-R M.1371-6, Table 51. Each code is a classification and carries
  no vessel model or design-class claim.
- `openflights.txt` contains the third-field code `A320` from `planes.dat` at
  commit `3b0e4d82e0f1c660c706c92bc00dec608a7d8eab`, line 15. OpenFlights
  publishes its database under ODbL and applies DBCL to individual contents;
  ODbL sets attribution and share-alike terms for public derived databases. Its
  source page says plane data was derived from Wikipedia and may be subject to GFDL.
  This fixture copies only the code field, carries the OpenFlights source
  attribution, and records the upstream notices in `sources.json`. The
  repository's software license does not change that data notice.

## Synthetic test mutations

`reference.ttl` marks synthetic sources as `ex:synthetic`. Added values,
unresolved references, crosswalk candidates, and valid-time history exist only
to test CQ behavior. They are not Wikidata, AIS or OpenFlights claims.

The A320 crosswalk is a candidate based on the source records. It does not
assert that an aircraft-type designator uniquely identifies a model variant or
an individual airframe.

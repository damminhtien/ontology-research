# Ontology Changelog

Generated from `registry/releases.json` by `tools/manage_ontology.py release`. Do not edit by hand.

## core

### 2.0.0 (2026-11-12T08:00:34Z) - MAJOR

Commit: `bff8a29`

- - [MAJOR] LocationAssertion: class removed
- ~ [MAJOR] alias: range: 'http://www.w3.org/2001/XMLSchema#string' -> 'union(http://www.w3.org/1999/02/22-rdf-syntax-ns#langString, http://www.w3.org/2001/XMLSchema#string)'

#### Migration

Remove core:LocationAssertion after migrating location records to assertion:Assertion; allow core:alias as xsd:string or rdf:langString.

Migration script: `migrations/core/1.0.0_to_2.0.0.rq`

### 1.0.0 (2026-09-17T12:02:11Z) - MAJOR

Commit: `4227a35`

- ~ [PATCH] Event: comment: updated
- ~ [PATCH] InformationObject: comment: updated
- ~ [MAJOR] LocationAssertion: comment: updated; parents removed: ['https://damminhtien.github.io/ontology-research/ontology/core#Event']; parents added: ['https://damminhtien.github.io/ontology-research/ontology/core#InformationObject']
- ~ [MAJOR] hasConfidence: domain: 'https://damminhtien.github.io/ontology-research/ontology/core#Event' -> 'https://damminhtien.github.io/ontology-research/ontology/core#Entity'
- ~ [MAJOR] hasSource: domain: 'https://damminhtien.github.io/ontology-research/ontology/core#Event' -> 'https://damminhtien.github.io/ontology-research/ontology/core#Entity'
- ~ [MAJOR] validFrom: domain: 'https://damminhtien.github.io/ontology-research/ontology/core#Event' -> 'https://damminhtien.github.io/ontology-research/ontology/core#InformationObject'
- ~ [MAJOR] validUntil: domain: 'https://damminhtien.github.io/ontology-research/ontology/core#Event' -> 'https://damminhtien.github.io/ontology-research/ontology/core#InformationObject'

#### Migration

A statement is an information object, never an event. Domain changes: core:validFrom/core:validUntil now core:InformationObject, core:hasSource/core:hasConfidence now core:Entity and core:LocationAssertion subclassed core:InformationObject instead of core:Event, so an assertion carrying validity, provenance and confidence is not inferred as an event. Re-run make validate and re-materialize derived graphs.

### 0.1.0 (2026-08-26T07:05:33Z) - NONE

Commit: `72415c7`

- Initial baseline release.

## aviation

### 0.2.0 (2026-11-24T08:16:08Z) - MINOR

Commit: `265a692`

- + [MINOR] icaoAircraftDescription: data-property added
- + [MINOR] icaoDescription: data-property added
- + [MINOR] icaoEngineCount: data-property added
- + [MINOR] icaoEngineType: data-property added
- + [MINOR] icaoManufacturerCode: data-property added
- + [MINOR] icaoModelName: data-property added
- + [MINOR] icaoModelNumber: data-property added
- + [MINOR] icaoModelVersion: data-property added
- + [MINOR] icaoWakeTurbulenceCategory: data-property added

### 0.1.0 (2026-11-24T06:32:26Z) - NONE

Commit: `cc24b54`

- Initial baseline release.

## maritime

### 0.1.0 (2026-11-24T06:32:26Z) - NONE

Commit: `cc24b54`

- Initial baseline release.

## sensor

### 0.1.0 (2026-08-27T14:02:27Z) - NONE

Commit: `4cbf25d`

- Initial baseline release.

## tracking

### 0.2.0 (2026-11-12T07:35:04Z) - MINOR

Commit: `bff8a29`

- + [MINOR] ObservationResult: class added
- + [MINOR] evidence: object-property added
- + [MINOR] evidenceSource: object-property added
- + [MINOR] locator: data-property added
- + [MINOR] measurement: object-property added
- + [MINOR] measurementName: data-property added
- + [MINOR] measurementUnit: data-property added
- + [MINOR] measurementValue: data-property added
- + [MINOR] position: object-property added
- + [MINOR] resultOf: object-property added
- + [MINOR] spanEnd: data-property added
- + [MINOR] spanStart: data-property added
- + [MINOR] spanUnit: data-property added

### 0.1.0 (2026-08-27T14:02:27Z) - NONE

Commit: `4cbf25d`

- Initial baseline release.

## assertion

### 1.1.0 (2026-11-12T07:35:04Z) - MINOR

Commit: `bff8a29`

- + [MINOR] evidence: object-property added
- + [MINOR] evidenceSource: object-property added
- + [MINOR] locator: data-property added
- + [MINOR] retractionReason: data-property added
- + [MINOR] retracts: object-property added
- + [MINOR] spanEnd: data-property added
- + [MINOR] spanStart: data-property added
- + [MINOR] spanUnit: data-property added
- + [MINOR] subjectReference: object-property added
- ~ [PATCH] Assertion: comment: updated

### 1.0.0 (2026-09-17T12:02:35Z) - MAJOR

Commit: `4227a35`

- ~ [MAJOR] literalValue: range: 'http://www.w3.org/2001/XMLSchema#string' -> 'http://www.w3.org/2000/01/rdf-schema#Literal'

#### Migration

assertion:literalValue range widened xsd:string -> rdfs:Literal so a typed (xsd:decimal) or language-tagged literal object can be mapped without losing its datatype. Existing data is unchanged; the SHACL shape now requires a literal rather than a string, and object representation is hasObject XOR literalValue.

### 0.1.0 (2026-09-17T12:02:07Z) - NONE

Commit: `4227a35`

- Initial baseline release.

## identity

### 1.0.0 (2026-11-12T07:35:04Z) - MAJOR

Commit: `bff8a29`

- + [MINOR] Identifier: class added
- + [MINOR] identifierScheme: data-property added
- + [MINOR] identifierValue: data-property added
- + [MINOR] identifies: object-property added
- + [MINOR] referenceText: data-property added
- ~ [MAJOR] UnresolvedReference: comment: updated; parents removed: ['https://damminhtien.github.io/ontology-research/ontology/core#Entity']

#### Migration

Make identity:UnresolvedReference disjoint with and separate from core:Entity; introduce identity:Identifier as a first-class information object. Historical unresolved placeholders must not be typed as world entities.

### 0.1.0 (2026-09-12T11:22:11Z) - NONE

Commit: `4393292`

- Initial baseline release.

## location

### 0.1.0 (2026-08-27T14:02:26Z) - NONE

Commit: `4cbf25d`

- Initial baseline release.

## organization

### 0.1.0 (2026-08-27T14:02:26Z) - NONE

Commit: `4cbf25d`

- Initial baseline release.

## vehicle

### 1.1.0 (2026-11-25T05:24:30Z) - MINOR

Commit: `5ffc7a0`

- + [MINOR] operatedBy: object-property added
- + [MINOR] ownedBy: object-property added

### 1.0.0 (2026-11-25T04:57:17Z) - MAJOR

Commit: `19acfef`

- ~ [MAJOR] hasSpecification: domain: 'https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#VehicleModel' -> 'https://damminhtien.github.io/ontology-research/ontology/core#Entity'

#### Migration

Broaden hasSpecification to core:Entity; SHACL restricts use to model and design class.

### 0.2.0 (2026-11-24T10:22:16Z) - MINOR

Commit: `e1c48e1`

- + [MINOR] reportedClassificationCode: data-property added

### 0.1.0 (2026-11-24T06:32:26Z) - NONE

Commit: `cc24b54`

- Initial baseline release.


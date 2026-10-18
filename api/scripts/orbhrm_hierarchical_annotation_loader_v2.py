#!/usr/bin/env python3
"""Readable, one-shot hierarchical ORBHRM annotation catalog + safe loader.

This file is intentionally BOTH the annotation source of truth and the loader.
Unlike the earlier opaque Base64 seed, every curated table/column annotation is
visible below in ``CATALOG`` and can be reviewed/edited in source control.

What it writes for the datasource HR Test DB Dump:
  * legacy table ``description`` / column ``annotation`` so the CURRENT SQL
    generation prompt receives the reviewed business semantics immediately;
  * normalized hierarchical table fields used by the compact table identity;
  * normalized hierarchical column fields used by the independent M3 column
    identity index;
  * live Oracle physical column metadata for every column in the curated tables;
  * review flags for columns whose business meaning is intentionally uncertain;
  * reviewed data-quality notes, display-label columns, transformed joins and
    the PYCODMAS lookup-source declaration included in the catalog.

Safety:
  * hard-locked to one datasource UUID/name/tenant/schema/engine;
  IMPORTANT: the metadata schema key is canonicalized to datasource.default_schema
  (`orbhrm`) even though Oracle itself stores the physical owner as ORBHRM;
  * dry-run by default; writes require --apply;
  * positively introspects every selected live Oracle table before writes;
  * no passwords/connection strings are embedded here;
  * every Postgres write is scoped by datasource_id + tenant + schema;
  * first import fills the catalog; reruns PRESERVE later frontend edits unless
    --force-curated is explicitly supplied;
  * reindexing is a separate post-commit phase, so embedding/provider failures
    cannot roll back the annotation transaction.

Recommended accuracy workflow (run from InsightX/api):

    # 1) Review the readable catalog without touching a DB
    python scripts/orbhrm_hierarchical_annotation_loader.py --export-markdown /tmp/orbhrm-catalog.md

    # 2) Core/gold-suite HR semantics first
    python scripts/orbhrm_hierarchical_annotation_loader.py --wave 1
    python scripts/orbhrm_hierarchical_annotation_loader.py --wave 1 --apply --reindex --index-code-domains
    # run retrieval regression here

    # 3) Broader HR support
    python scripts/orbhrm_hierarchical_annotation_loader.py --wave 2 --apply --reindex
    # run retrieval regression here

    # 4) Payroll/tax
    python scripts/orbhrm_hierarchical_annotation_loader.py --wave 3 --apply --reindex
    # run retrieval regression here

    # Or populate all curated tables in one pass:
    python scripts/orbhrm_hierarchical_annotation_loader.py --wave all --apply --reindex --index-code-domains

Before reindexing, enable the Phase-D flags in api/.env and restart the backend:

    RETRIEVAL_NORMALIZED_TABLE_IDENTITY_ENABLED=true
    M3_COLUMN_INDEX_ENABLED=true

The catalog deliberately leaves uncertain legacy columns semantically blank or
flags them needs_review=True rather than inventing facts that could poison schema
linking. Those rows remain visible/editable in the frontend and retain physical
name/type/key metadata in the column identity index.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

HERE = Path(__file__).resolve()
_API_DIR = HERE.parents[1] if HERE.parent.name == "scripts" else HERE.parent
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

from app.db.models.annotation import ColumnAnnotation, TableAnnotation, TableRelationship
from app.db.models.code_domain import CodeLookupSource
from app.db.session import AsyncSessionLocal
from app.modules.datasources.schema_inspector import inspect_table_columns
from app.modules.datasources.service import get_datasource_runtime_config


CATALOG = {'code_lookup_source': {'code_column': 'PYSOFCDE',
                        'discriminator_column': 'PYHDRCDE',
                        'filter_column': 'PYCOMCDE',
                        'filter_value': '999',
                        'label_column': 'PYCODDES',
                        'reference_format': 'concatenated',
                        'table_name': 'PYCODMAS'},
 'columns': {'ABSENT_APPROVAL_APPLICATION.ABSENT_FROM': {'business_description': 'Start date of the requested or '
                                                                                 'approved absence period.',
                                                         'legacy_annotation': 'Start date of the requested or '
                                                                              'approved absence period.',
                                                         'semantic_role': 'date',
                                                         'synonyms': ['absence start'],
                                                         'temporal_role': 'effective_from'},
             'ABSENT_APPROVAL_APPLICATION.ABSENT_TO': {'business_description': 'End date of the requested or '
                                                                               'approved absence period.',
                                                       'legacy_annotation': 'End date of the requested or approved '
                                                                            'absence period.',
                                                       'semantic_role': 'date',
                                                       'synonyms': ['absence end'],
                                                       'temporal_role': 'effective_to'},
             'ABSENT_APPROVAL_APPLICATION.APPLY_DATE': {'business_description': 'Application Submission Date.',
                                                        'legacy_annotation': 'Application Submission Date. The date '
                                                                             'the leave application was initiated. '
                                                                             'Different from the date the leave '
                                                                             'starts or ends.'},
             'ABSENT_APPROVAL_APPLICATION.APPLY_FOR': {'business_description': 'Application Type Label.',
                                                       'legacy_annotation': 'Application Type Label. The reason for '
                                                                            'applying. All values in this column are '
                                                                            "'Absent Approval'."},
             'ABSENT_APPROVAL_APPLICATION.APPLY_STATUS': {'business_description': 'Current workflow status of the '
                                                                                  'absence application.',
                                                          'legacy_annotation': 'Current workflow status of the '
                                                                               'absence application.',
                                                          'semantic_role': 'status',
                                                          'synonyms': ['application status', 'absence status'],
                                                          'value_semantics': {'APR': 'approved',
                                                                              'CAN': 'cancelled',
                                                                              'NEW': 'pending/new',
                                                                              'REJ': 'rejected'}},
             'ABSENT_APPROVAL_APPLICATION.APPROVER_CODE': {'business_description': 'Approver Employee Code.',
                                                           'legacy_annotation': 'Approver Employee Code. The '
                                                                                'employee code of the approver.'},
             'ABSENT_APPROVAL_APPLICATION.APPROVER_COMMENTS': {'business_description': 'The comments/remarks of the '
                                                                                       'approver in free text if any '
                                                                                       'regarding the leave applied '
                                                                                       'for.',
                                                               'legacy_annotation': 'The comments/remarks of the '
                                                                                    'approver in free text if any '
                                                                                    'regarding the leave applied '
                                                                                    'for.'},
             'ABSENT_APPROVAL_APPLICATION.APPROVE_DATE': {'business_description': 'The date and time the application '
                                                                                  'was approved.',
                                                          'legacy_annotation': 'The date and time the application '
                                                                               'was approved.'},
             'ABSENT_APPROVAL_APPLICATION.COMPANY_CODE': {'business_description': 'Company code on the absence '
                                                                                  'application.',
                                                          'legacy_annotation': 'Company code on the absence '
                                                                               'application.',
                                                          'semantic_role': 'code',
                                                          'synonyms': ['company code'],
                                                          'value_semantics': {'known_business_values': ['200', '100'],
                                                                              'known_invalid_values': ['201']}},
             'ABSENT_APPROVAL_APPLICATION.EMPLOYEE_CODE': {'business_description': 'Employee Code.',
                                                           'legacy_annotation': 'Employee Code. Identify the company '
                                                                                'employee uniquely.',
                                                           'semantic_role': 'identifier',
                                                           'synonyms': ['employee code',
                                                                        'employee ID',
                                                                        'staff code',
                                                                        'personnel number']},
             'ABSENT_APPROVAL_APPLICATION.INSERT_BY': {'business_description': 'Created-By Employee Code.',
                                                       'legacy_annotation': 'Created-By Employee Code. The '
                                                                            'identifier for who inserted the leave. '
                                                                            'Usually the employee code, but could be '
                                                                            'system generated as well in which case '
                                                                            "it will be 'SYSTEM'.",
                                                       'semantic_role': 'audit'},
             'ABSENT_APPROVAL_APPLICATION.INSERT_DATE': {'business_description': 'Row Creation Date.',
                                                         'legacy_annotation': 'Row Creation Date. The date the leave '
                                                                              'application was initiated. Different '
                                                                              'from the date the leave starts or '
                                                                              'ends. Usually equals to the column '
                                                                              "'APPLY_DATE' but sometimes contains "
                                                                              'the timestamp as well which '
                                                                              "'APPLY_DATE' does not.",
                                                         'semantic_role': 'audit',
                                                         'temporal_role': 'audit_timestamp'},
             'ABSENT_APPROVAL_APPLICATION.REASON': {'business_description': 'Reason code for the absence or '
                                                                            'out-of-station application.',
                                                    'extended_annotation': 'This is not the employee '
                                                                           'employment/category classification. For '
                                                                           'employee category join EMPLOYEE_CODE to '
                                                                           'PYEMPMAS.PYEMPCDE and use '
                                                                           'PYEMPMAS.PYCATCDE.',
                                                    'legacy_annotation': 'Reason code for the absence or '
                                                                         'out-of-station application. This is not '
                                                                         'the employee employment/category '
                                                                         'classification. For employee category join '
                                                                         'EMPLOYEE_CODE to PYEMPMAS.PYEMPCDE and use '
                                                                         'PYEMPMAS.PYCATCDE.',
                                                    'semantic_role': 'code',
                                                    'synonyms': ['absence reason', 'outstation reason'],
                                                    'value_semantics': {'code_domain': 'XL'}},
             'ABSENT_APPROVAL_APPLICATION.REMARKS': {'business_description': 'Remarks in the application.',
                                                     'legacy_annotation': 'Remarks in the application. If the '
                                                                          'employee applying for the leave had '
                                                                          'anything extra/descriptive to say about '
                                                                          'the leave applied for in free text.'},
             'ABSENT_APPROVAL_APPLICATION.UPDATE_BY': {'business_description': 'Last-Updated-By Employee Code.',
                                                       'legacy_annotation': 'Last-Updated-By Employee Code. Recorded '
                                                                            'employee code of who updated the '
                                                                            'application. Sometimes it is equal to '
                                                                            'the employee code who initiated the '
                                                                            'application, but not always or '
                                                                            'necessarily so.',
                                                       'semantic_role': 'audit'},
             'ABSENT_APPROVAL_APPLICATION.UPDATE_DATE': {'business_description': 'Last-Update Timestamp.',
                                                         'legacy_annotation': 'Last-Update Timestamp. The date the '
                                                                              'application was updated. Usually '
                                                                              'equals to the date in the column '
                                                                              '`APPROVE_DATE` as this is the last '
                                                                              'update, but the `APPROVE_DATE` column '
                                                                              'also contains a timestamp which this '
                                                                              'column does not contain.',
                                                         'semantic_role': 'audit',
                                                         'temporal_role': 'audit_timestamp'},
             'PYACSENY.APPLICANT_REMARKS': {'business_description': 'Applicant remarks.',
                                            'legacy_annotation': 'Applicant remarks. Detailed remarks from the '
                                                                 'applicant or employee regarding the reason behind '
                                                                 'applying for out of station duty.'},
             'PYACSENY.OPRSTAMP': {'business_description': 'Approver/Operator Code.',
                                   'legacy_annotation': 'Approver/Operator Code. Employee Code of the person who '
                                                        'processed/approved the application.',
                                   'semantic_role': 'audit'},
             'PYACSENY.PYCOMCDE': {'business_description': 'Company code identifying the organization unit.',
                                   'legacy_annotation': 'Company code identifying the organization unit.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYACSENY.PYDATETO': {'business_description': 'Out-of-Station Period End Date.',
                                   'legacy_annotation': 'Out-of-Station Period End Date. The full-day (or multi-day) '
                                                        'duty period. Pure dates, no time component.'},
             'PYACSENY.PYDATFRM': {'business_description': 'Out-of-Station Period Start Date.',
                                   'legacy_annotation': 'Out-of-Station Period Start Date. The full-day (or '
                                                        'multi-day) duty period. Pure dates, no time component.'},
             'PYACSENY.PYEMPCDE': {'business_description': 'Employee code/identifier for the employee applying for '
                                                           'out of station duty.',
                                   'legacy_annotation': 'Employee code/identifier for the employee applying for out '
                                                        'of station duty.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYACSENY.PYLOGTYP': {'business_description': 'Data type - Branch or office (Default value B)',
                                   'legacy_annotation': 'Data type - Branch or office (Default value B)'},
             'PYACSENY.PYSTATUS': {'business_description': 'Application Status.',
                                   'legacy_annotation': 'Application Status. Status of the approval process in 3 '
                                                        "letter short code. Usually 'APR', 'NEW', 'REJ', 'CAN'."},
             'PYACSENY.PYSTSDTE': {'business_description': 'Status/Submission Date.',
                                   'legacy_annotation': 'Status/Submission Date. Date of out of station duty applied '
                                                        'for. Date the application record was created or its status '
                                                        'last set, consistent with a mix of advance applications, '
                                                        'same-day submissions, and retroactively-logged historical '
                                                        'entries.'},
             'PYACSENY.PYSTSTYP': {'business_description': 'Duty/Absence Reason Code.',
                                   'extended_annotation': 'Duty/Absence Reason Code. XL006, XL002, XL004, '
                                                          'XL003/XL001/XL005  — all codes for absence/Outstation '
                                                          'Reason category. JOIN PATTERN — value is a concatenation '
                                                          'of two PYCODMAS columns. MUST join as: `JOIN PYCODMAS cm '
                                                          'ON cm.PYHDRCDE || cm.PYSOFCDE ` = <alias>.<COLUMN>`',
                                   'legacy_annotation': 'Duty/Absence Reason Code. XL006, XL002, XL004, '
                                                        'XL003/XL001/XL005  — all codes for absence/Outstation '
                                                        'Reason category. JOIN PATTERN — value is a concatenation of '
                                                        'two PYCODMAS columns. MUST join as: `JOIN PYCODMAS cm ON '
                                                        'cm.PYHDRCDE || cm.PYSOFCDE ` = <alias>.<COLUMN>`'},
             'PYACSENY.REMARKSS': {'business_description': "Approver's Short Remark.",
                                   'legacy_annotation': "Approver's Short Remark. If approved, the approver's "
                                                        'remarks if any.'},
             'PYACSENY.TIMSTAMP': {'business_description': 'Processing Timestamp.',
                                   'legacy_annotation': 'Processing Timestamp. Timestamp of the last update to the '
                                                        'record. Standard audit timestamp, full date+time.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYACSLOG.AUTHCODE': {'business_description': 'Approving Authority Code.',
                                   'extended_annotation': 'Approving Authority Code. Who approved the modification. '
                                                          "Employee ID. opulated almost exclusively on LGSTATUS='Y' "
                                                          "rows — 'SYSTEM' (2,371, automated trigger action) or a "
                                                          'real employee/operator code (269 rows across 4 operators, '
                                                          'human override of the same process)',
                                   'legacy_annotation': 'Approving Authority Code. Who approved the modification. '
                                                        "Employee ID. opulated almost exclusively on LGSTATUS='Y' "
                                                        "rows — 'SYSTEM' (2,371, automated trigger action) or a real "
                                                        'employee/operator code (269 rows across 4 operators, human '
                                                        'override of the same process)'},
             'PYACSLOG.AUTHRSLT': {'business_description': 'Authentication Result Code.',
                                   'legacy_annotation': 'Authentication Result Code. Default value 0, with rare 1/5 '
                                                        'values.'},
             'PYACSLOG.AUTHTYPE': {'business_description': 'Authentication method reported by the terminal.',
                                   'legacy_annotation': 'Authentication method reported by the terminal.',
                                   'semantic_role': 'code',
                                   'synonyms': ['authentication type'],
                                   'value_semantics': {'128': 'fingerprint', '256': 'facial recognition'}},
             'PYACSLOG.BRANCODE': {'business_description': 'Branch code where the action was performed.',
                                   'legacy_annotation': 'Branch code where the action was performed. By default '
                                                        'branch code only one value 201.'},
             'PYACSLOG.CHECKFLG': {'business_description': 'Check Flag.',
                                   'legacy_annotation': 'Check Flag. Flag indicating whether the log entry passed '
                                                        'validation checks. Boolean value. Default 0, all 0 in '
                                                        'column.'},
             'PYACSLOG.COMPCODE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code. Three‑character company identifier',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYACSLOG.EMPLCODE': {'business_description': 'Biometric-device representation of the employee '
                                                           'identifier.',
                                   'extended_annotation': 'This value is device formatted or padded and must use the '
                                                          'approved normalization relationship before joining to '
                                                          'PYEMPMAS.PYEMPCDE.',
                                   'legacy_annotation': 'Biometric-device representation of the employee identifier. '
                                                        'This value is device formatted or padded and must use the '
                                                        'approved normalization relationship before joining to '
                                                        'PYEMPMAS.PYEMPCDE.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['device employee code', 'biometric employee ID']},
             'PYACSLOG.FUNCNUMB': {'business_description': 'Functional number, all 0.',
                                   'legacy_annotation': 'Functional number, all 0. Default value 0, null on '
                                                        'face-terminal rows.'},
             'PYACSLOG.LGSTATUS': {'business_description': 'Late or early-exit waiver status applied to the punch '
                                                           'record.',
                                   'extended_annotation': 'Late-Approval Waiver Flag. Log status default value N. '
                                                          'Late or early exit modification and approval changes to '
                                                          "'Y'. `'Y'` = late arrival retroactively WAIVED due to "
                                                          'approved outstation duty (set by '
                                                          "`ABSENT_APPROVAL_APPLICATION`'s trigger). `'N'` = normal. "
                                                          'Not a general status flag.',
                                   'legacy_annotation': 'Late or early-exit waiver status applied to the punch '
                                                        'record.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['late waiver', 'approved late waiver'],
                                   'value_semantics': {'N': 'normal/not waived',
                                                       'Y': 'late/early-exit event retroactively waived/approved'}},
             'PYACSLOG.LOGDTIME': {'business_description': 'Timestamp of the biometric or access event.',
                                   'legacy_annotation': 'Timestamp of the biometric or access event.',
                                   'semantic_role': 'timestamp',
                                   'synonyms': ['punch timestamp', 'access time'],
                                   'temporal_role': 'event_timestamp'},
             'PYACSLOG.LOGINDEX': {'business_description': 'Log Entry Sequence Number.',
                                   'legacy_annotation': 'Log Entry Sequence Number. Unique identifier for the log '
                                                        'entry (primary key). A pure auto-incrementing unique '
                                                        'sequence number.'},
             'PYACSLOG.NODECODE': {'business_description': 'Terminal/Node ID/Machine number.',
                                   'legacy_annotation': 'Terminal/Node ID/Machine number. \tNumeric terminal '
                                                        'identifier — 3, 5, 6, 8 (the four standard fingerprint '
                                                        'terminals) and 9 (the facial-recognition terminal, '
                                                        'confirmed via its exact row-count match with AUTHTYPE=256). '
                                                        'Which machine, upstairs or downstairs.'},
             'PYACSLOG.NODINDEX': {'business_description': 'Node Sub-Index.',
                                   'legacy_annotation': 'Node Sub-Index. Default number 0. Indicates  if the machine '
                                                        'has any index number.'},
             'PYACSLOG.OPENRSLT': {'business_description': 'Door-Open Result Code.',
                                   'legacy_annotation': 'Door-Open Result Code. Default value 0 Constant 0 where '
                                                        'populated (success), null specifically on FACE_TERMINAL '
                                                        'rows.'},
             'PYACSLOG.REMARKSS': {'business_description': 'Textual remarks or notes for the log entry.',
                                   'legacy_annotation': 'Textual remarks or notes for the log entry. Some values are '
                                                        "'informed', 'medical emergency'."},
             'PYACSLOG.SLOGTIME': {'business_description': 'Secondary log timestamp for a related sub‑process.',
                                   'legacy_annotation': 'Secondary log timestamp for a related sub‑process. Machine '
                                                        'vs database entry. This stores database time entry.'},
             'PYACSLOG.TERMNAME': {'business_description': 'Human-readable terminal or device location/name.',
                                   'coverage_note': 'Terminal labels contain casing, spacing and spelling drift.',
                                   'extended_annotation': 'Terminal Display Name. Name of the terminal or '
                                                          'workstation where the action occurred. Which floor the '
                                                          'machine was punched from and North or South. Data-quality '
                                                          'note: significant casing/spelling drift across entries '
                                                          'referring to the same physical terminal ("ERA FT 3rd '
                                                          'floor South in" vs "Era FT 3rd floor  South In" with '
                                                          'inconsistent capitalization and double-spacing).',
                                   'legacy_annotation': 'Human-readable terminal or device location/name.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['terminal name', 'device location']},
             'PYACSUSR.AUTHTYPE': {},
             'PYACSUSR.COMPCODE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYACSUSR.EMPLCODE': {'business_description': 'Employee identifier.',
                                   'legacy_annotation': 'Employee identifier.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYACSUSR.EMPLDEPT': {},
             'PYACSUSR.EMPLDESC': {},
             'PYACSUSR.EMPLNAME': {},
             'PYACSUSR.EMPLNUMB': {},
             'PYACSUSR.PRIVILCD': {},
             'PYACSUSR.PYEXPDTE': {},
             'PYACSUSR.PYGRUPID': {},
             'PYACSUSR.PYREGDTE': {},
             'PYADDMAS.ACTVEFLG': {'business_description': 'Active Flag.',
                                   'legacy_annotation': "Active Flag. Whether this address is active 'A' or not."},
             'PYADDMAS.ADDRCITY': {'business_description': 'Address City.', 'legacy_annotation': 'Address City.'},
             'PYADDMAS.ADDRCNRY': {'business_description': 'Address Country.',
                                   'legacy_annotation': 'Address Country.'},
             'PYADDMAS.ADDRLN01': {'business_description': 'Address Line 1.', 'legacy_annotation': 'Address Line 1.'},
             'PYADDMAS.ADDRLN02': {'business_description': 'Address Line 2.', 'legacy_annotation': 'Address Line 2.'},
             'PYADDMAS.ADDRLN03': {'business_description': 'Address Line 3.', 'legacy_annotation': 'Address Line 3.'},
             'PYADDMAS.ADDRTYPE': {'business_description': 'Address Type — likely Present/Permanent address '
                                                           "(AY001/AY002 → PYCODMAS PYHDRCDE='AY')",
                                   'legacy_annotation': 'Address Type — likely Present/Permanent address '
                                                        "(AY001/AY002 → PYCODMAS PYHDRCDE='AY')"},
             'PYADDMAS.COMPCODE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. '200' for ERA Infotech LTD.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYADDMAS.DEPNNUMB': {'business_description': "Dependent number — 0 = the employee's own address; "
                                                           "nonzero would represent a dependent's address (schema "
                                                           'supports it, none present here).',
                                   'legacy_annotation': "Dependent number — 0 = the employee's own address; nonzero "
                                                        "would represent a dependent's address (schema supports it, "
                                                        'none present here).'},
             'PYADDMAS.EMPLCODE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYADDMAS.FAXNUMBR': {'business_description': 'Fax Number.', 'legacy_annotation': 'Fax Number.'},
             'PYADDMAS.OPRSTAMP': {'business_description': 'Operator Stamp on who last updated the row.',
                                   'legacy_annotation': 'Operator Stamp on who last updated the row.',
                                   'semantic_role': 'audit'},
             'PYADDMAS.POSTCODE': {'business_description': 'Address Post Code.',
                                   'legacy_annotation': 'Address Post Code.'},
             'PYADDMAS.TELNUMBR': {'business_description': 'Telephone/mobile number.',
                                   'legacy_annotation': 'Telephone/mobile number.'},
             'PYADDMAS.TIMSTAMP': {'business_description': 'Timestamp of when the last update to the row occured.',
                                   'legacy_annotation': 'Timestamp of when the last update to the row occured.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYASBECL.CNSDRFLG': {'business_description': 'Rule consideration or applicability flag.',
                                   'extended_annotation': 'Do not assign a stronger expansion until application '
                                                          'logic confirms it.',
                                   'legacy_annotation': 'Rule consideration or applicability flag. Do not assign a '
                                                        'stronger expansion until application logic confirms it.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['consideration flag']},
             'PYASBECL.DISBRSAL': {'business_description': 'Salary-related disbursement configuration flag.',
                                   'extended_annotation': 'Not sufficiently populated in supplied data to assign a '
                                                          'stronger meaning.',
                                   'legacy_annotation': 'Salary-related disbursement configuration flag. Not '
                                                        'sufficiently populated in supplied data to assign a '
                                                        'stronger meaning.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['salary disbursement flag']},
             'PYASBECL.DISBRSPF': {'business_description': 'Provident-fund related disbursement or applicability '
                                                           'flag.',
                                   'extended_annotation': 'Y/N is observed; exact operational wording should remain '
                                                          'unverified.',
                                   'legacy_annotation': 'Provident-fund related disbursement or applicability flag. '
                                                        'Y/N is observed; exact operational wording should remain '
                                                        'unverified.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['PF disbursement flag']},
             'PYASBECL.DPERNCDE': {'business_description': 'Dependent or related payroll component code used by the '
                                                           'benefit rule.',
                                   'legacy_annotation': 'Dependent or related payroll component code used by the '
                                                        'benefit rule.',
                                   'semantic_role': 'code',
                                   'synonyms': ['dependent payroll component']},
             'PYASBECL.DURSLBFR': {'business_description': 'Lower bound of the service-duration slab.',
                                   'legacy_annotation': 'Lower bound of the service-duration slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['minimum years of service', 'service years from'],
                                   'unit': 'years'},
             'PYASBECL.DURSLBTO': {'business_description': 'Upper bound of the service-duration slab.',
                                   'legacy_annotation': 'Upper bound of the service-duration slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['maximum years of service', 'service years to'],
                                   'unit': 'years'},
             'PYASBECL.ERPERCNT': {'business_description': 'Employer or benefit percentage configured for this '
                                                           'service slab.',
                                   'legacy_annotation': 'Employer or benefit percentage configured for this service '
                                                        'slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['employer percentage', 'benefit percentage'],
                                   'unit': 'percent'},
             'PYASBECL.MLTPLFAC': {'business_description': 'Benefit payout or calculation multiplier.',
                                   'legacy_annotation': 'Benefit payout or calculation multiplier.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['benefit multiplier'],
                                   'unit': 'multiplier'},
             'PYASBECL.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYASBECL.PYCLSCDE': {'business_description': 'Benefit eligibility class code.',
                                   'legacy_annotation': 'Benefit eligibility class code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['benefit class']},
             'PYASBECL.PYCLSDES': {'business_description': 'Human-readable description of the benefit eligibility '
                                                           'class.',
                                   'legacy_annotation': 'Human-readable description of the benefit eligibility '
                                                        'class.',
                                   'semantic_role': 'label',
                                   'synonyms': ['benefit class description']},
             'PYASBECL.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYASBECL.PYCONFLG': {'business_description': 'Employee confirmation or probation criterion used by the '
                                                           'benefit class.',
                                   'legacy_annotation': 'Employee confirmation or probation criterion used by the '
                                                        'benefit class.',
                                   'semantic_role': 'code',
                                   'synonyms': ['confirmation status'],
                                   'value_semantics': {'C': 'confirmed', 'P': 'probationary'}},
             'PYASBECL.PYEMPTYP': {'business_description': 'Employee-type criterion for this benefit rule.',
                                   'legacy_annotation': 'Employee-type criterion for this benefit rule.',
                                   'semantic_role': 'code',
                                   'synonyms': ['employee type'],
                                   'value_semantics': {'code_domain': 'TY'}},
             'PYASBECL.PYERDDCD': {'business_description': 'Payroll earning or deduction component to which this '
                                                           'benefit rule applies.',
                                   'legacy_annotation': 'Payroll earning or deduction component to which this '
                                                        'benefit rule applies.',
                                   'semantic_role': 'code',
                                   'synonyms': ['benefit payroll component']},
             'PYASBECL.PYMAXPRD': {'business_description': 'Upper service-period configuration field used by the '
                                                           'benefit class.',
                                   'extended_annotation': 'Exact unit or business interpretation should remain '
                                                          'unverified until confirmed from application logic.',
                                   'legacy_annotation': 'Upper service-period configuration field used by the '
                                                        'benefit class. Exact unit or business interpretation should '
                                                        'remain unverified until confirmed from application logic.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['maximum service period']},
             'PYASBECL.PYMINPRD': {'business_description': 'Lower service-period configuration field used by the '
                                                           'benefit class.',
                                   'extended_annotation': 'Exact unit or business interpretation should remain '
                                                          'unverified until confirmed from application logic.',
                                   'legacy_annotation': 'Lower service-period configuration field used by the '
                                                        'benefit class. Exact unit or business interpretation should '
                                                        'remain unverified until confirmed from application logic.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['minimum service period']},
             'PYASBECL.RCSTATUS': {'business_description': 'Legacy rule-status field.',
                                   'extended_annotation': 'Unpopulated or insufficient evidence in supplied data.',
                                   'legacy_annotation': 'Legacy rule-status field. Unpopulated or insufficient '
                                                        'evidence in supplied data.',
                                   'semantic_role': 'status',
                                   'synonyms': ['rule status']},
             'PYASBECL.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYATNLOG.PYAMOUNT': {'business_description': 'Designation seniority rank, hierarchy rank, Amount .',
                                   'extended_annotation': 'Designation seniority rank, hierarchy rank, Amount . '
                                                          'E.g., a small integer (8–17 range in this data), constant '
                                                          'per employee across all their rows — carried over from '
                                                          'the same reuse pattern found in PYCODMAS.PYAMOUNT under '
                                                          'the DG (Designation) category, where a lower number means '
                                                          'a more senior designation. ⚠ This is NOT a '
                                                          'management/authority indicator and NOT a proxy for '
                                                          'organizational headship — do not use it to identify "who '
                                                          'is in charge of" a division, department, or team. It '
                                                          'reflects designation seniority only, unconnected to any '
                                                          'formal reporting-line or people-management role.',
                                   'legacy_annotation': 'Designation seniority rank, hierarchy rank, Amount . E.g., '
                                                        'a small integer (8–17 range in this data), constant per '
                                                        'employee across all their rows — carried over from the same '
                                                        'reuse pattern found in PYCODMAS.PYAMOUNT under the DG '
                                                        '(Designation) category, where a lower number means a more '
                                                        'senior designation. ⚠ This is NOT a management/authority '
                                                        'indicator and NOT a proxy for organizational headship — do '
                                                        'not use it to identify "who is in charge of" a division, '
                                                        'department, or team. It reflects designation seniority '
                                                        'only, unconnected to any formal reporting-line or '
                                                        'people-management role.'},
             'PYATNLOG.PYATTDTE': {'business_description': 'Attendance date, Attendance Date.',
                                   'legacy_annotation': 'Attendance date, Attendance Date. E.g., the calendar day '
                                                        'this row represents, within 2017.'},
             'PYATNLOG.PYBRANCH': {'business_description': 'Branch/office location description.',
                                   'legacy_annotation': "Branch/office location description. Constant 'CORPORATE "
                                                        "HEAD OFFICE' for all rows in this extract — all 107 "
                                                        'employees work from the same location.'},
             'PYATNLOG.PYCOMCDE': {'business_description': 'Company code.',
                                   'legacy_annotation': "Company code. Constant '200' for every row in this extract "
                                                        '— soft-references the same company-code space used in '
                                                        'PYCODMAS.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYATNLOG.PYDESDES': {'business_description': 'Designation description, job title, Designation '
                                                           'Description .',
                                   'extended_annotation': 'Designation description, job title, Designation '
                                                          'Description . E.g., free text (ASSTT. PROGRAMMER, '
                                                          'PROGRAMMER, SR. PROGRAMMER, SYSTEM ANALYST, CHIEF '
                                                          "TECHNICAL OFFICER...), closely matching PYCODMAS's DG "
                                                          'category descriptions. Constant per employee. A job title '
                                                          '(e.g. "Chief Technical Officer") describes what role the '
                                                          "row's employee personally holds — it does not indicate "
                                                          'that employee manages or heads any specific '
                                                          'division/department/team; do not treat a senior-sounding '
                                                          'title found via PYDIVDES filtering as confirmation of '
                                                          'headship.',
                                   'legacy_annotation': 'Designation description, job title, Designation Description '
                                                        '. E.g., free text (ASSTT. PROGRAMMER, PROGRAMMER, SR. '
                                                        'PROGRAMMER, SYSTEM ANALYST, CHIEF TECHNICAL OFFICER...), '
                                                        "closely matching PYCODMAS's DG category descriptions. "
                                                        'Constant per employee. A job title (e.g. "Chief Technical '
                                                        'Officer") describes what role the row\'s employee '
                                                        'personally holds — it does not indicate that employee '
                                                        'manages or heads any specific division/department/team; do '
                                                        'not treat a senior-sounding title found via PYDIVDES '
                                                        'filtering as confirmation of headship.'},
             'PYATNLOG.PYDIVDES': {'business_description': 'Division description, team/product description, Division '
                                                           'Description .',
                                   'extended_annotation': 'Division description, team/product description, Division '
                                                          'Description . E.g., free text — a mix of internal ERA '
                                                          'InfoTech departments and client-project/product team '
                                                          'names (E.R.P, E-BDESH, STELAR-1 (BANK ASIA), MY-BANK, '
                                                          'ADMIN & PROCUREMENT...). One value, TEAM LEADER, looks '
                                                          'anomalous for a division and may be a data-entry '
                                                          'inconsistency. This is a descriptive label identifying '
                                                          "which division the row's employee belongs to — it is not "
                                                          'an organizational directory and has no linkage to who '
                                                          'heads or manages that division.',
                                   'legacy_annotation': 'Division description, team/product description, Division '
                                                        'Description . E.g., free text — a mix of internal ERA '
                                                        'InfoTech departments and client-project/product team names '
                                                        '(E.R.P, E-BDESH, STELAR-1 (BANK ASIA), MY-BANK, ADMIN & '
                                                        'PROCUREMENT...). One value, TEAM LEADER, looks anomalous '
                                                        'for a division and may be a data-entry inconsistency. This '
                                                        "is a descriptive label identifying which division the row's "
                                                        'employee belongs to — it is not an organizational directory '
                                                        'and has no linkage to who heads or manages that division.'},
             'PYATNLOG.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code. The unique identifier per employee.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYATNLOG.PYEMPNAM': {'business_description': 'Employee full name, denormalized onto every attendance '
                                                           'row.',
                                   'legacy_annotation': 'Employee full name, denormalized onto every attendance '
                                                        'row.'},
             'PYATNLOG.PYERLYFG': {'business_description': 'Early-departure marker.',
                                   'legacy_annotation': "Early-departure marker. Only ever 'E' when an employee "
                                                        'leaves early from work or blank when an employee leaves on '
                                                        'time - a simple presence/absence flag, not a true '
                                                        'multi-value flag field.'},
             'PYATNLOG.PYGRDDES': {'business_description': 'Employee team name (e.g., DEVELOPMENT TEAM, E.R.P, '
                                                           'ADMIN, etc)',
                                   'legacy_annotation': 'Employee team name (e.g., DEVELOPMENT TEAM, E.R.P, ADMIN, '
                                                        'etc)'},
             'PYATNLOG.PYHEAD': {'business_description': 'Report title, report caption, Report Header Text .',
                                 'extended_annotation': 'Report title, report caption, Report Header Text . E.g., a '
                                                        'static string (e.g. "Yearly Attendance Summary upto June, '
                                                        '2017") repeated identically on every row — an artifact of '
                                                        'the report this table was extracted from, not a per-row '
                                                        'business fact. Treat as decorative, not authoritative — the '
                                                        'actual date range of rows in this table may extend well '
                                                        'past what the caption implies.',
                                 'legacy_annotation': 'Report title, report caption, Report Header Text . E.g., a '
                                                      'static string (e.g. "Yearly Attendance Summary upto June, '
                                                      '2017") repeated identically on every row — an artifact of the '
                                                      'report this table was extracted from, not a per-row business '
                                                      'fact. Treat as decorative, not authoritative — the actual '
                                                      'date range of rows in this table may extend well past what '
                                                      'the caption implies.'},
             'PYATNLOG.PYHOLDES': {'business_description': 'Attendance status, day type, Daily Status Code.',
                                   'legacy_annotation': 'Attendance status, day type, Daily Status Code. E.g., P '
                                                        '(Present), H (Holiday), A (Absent), LV (Leave).'},
             'PYATNLOG.PYINTIME': {'business_description': 'Clock-in / first punch time for the day, HH:MM:SS AM/PM '
                                                           'text.',
                                   'legacy_annotation': 'Clock-in / first punch time for the day, HH:MM:SS AM/PM '
                                                        'text.'},
             'PYATNLOG.PYLATE': {'business_description': 'Combined late+early indicator text.It only ever takes one '
                                                         "literal value, 'L & E' when an employee is both late to "
                                                         'arrive at work and leaves early from the designated end of '
                                                         'office time.',
                                 'legacy_annotation': 'Combined late+early indicator text.It only ever takes one '
                                                      "literal value, 'L & E' when an employee is both late to "
                                                      'arrive at work and leaves early from the designated end of '
                                                      'office time.'},
             'PYATNLOG.PYLATEFG': {'business_description': 'Late-arrival marker.',
                                   'extended_annotation': "Late-arrival marker. Only ever takes the value 'L' when "
                                                          'an employee is late to arrive at work, or blank when an '
                                                          'employee is on time— a simple presence/absence flag, not '
                                                          'a true multi-value flag field. Only ever set on Present '
                                                          'days, never on Holiday/Absent/Leave days (verified).',
                                   'legacy_annotation': "Late-arrival marker. Only ever takes the value 'L' when an "
                                                        'employee is late to arrive at work, or blank when an '
                                                        'employee is on time— a simple presence/absence flag, not a '
                                                        'true multi-value flag field. Only ever set on Present days, '
                                                        'never on Holiday/Absent/Leave days (verified).'},
             'PYATNLOG.PYOUTTIM': {'business_description': 'Clock-out / last punch time for the day, HH:MM:SS AM/PM '
                                                           'text.',
                                   'legacy_annotation': 'Clock-out / last punch time for the day, HH:MM:SS AM/PM '
                                                        'text.'},
             'PYATNLOG.PYOVRTIM': {'business_description': 'Overtime duration for the day, stored as HH:MM:SS text '
                                                           '(not a true TIME/INTERVAL type).',
                                   'legacy_annotation': 'Overtime duration for the day, stored as HH:MM:SS text (not '
                                                        'a true TIME/INTERVAL type). Verified formula: PYOVRTIM = '
                                                        'max(PYWORKHR − 08:00:00, 0) — i.e., hours worked beyond a '
                                                        'standard 8-hour shift.'},
             'PYATNLOG.PYWORKHR': {'business_description': 'Net hours worked that day, HH:MM:SS text.',
                                   'legacy_annotation': 'Net hours worked that day, HH:MM:SS text. Verified formula: '
                                                        'PYWORKHR = PYOUTTIM − PYINTIME (truncated to the minute). '
                                                        'Null on non-working days (Holiday/Absent/Leave).'},
             'PYATNLOG.YEARHOLD': {'business_description': 'Fiscal-year/batch identifier, not a calendar year.',
                                   'legacy_annotation': 'Fiscal-year/batch identifier, not a calendar year. Constant '
                                                        '104 across the entire column.'},
             'PYATNYER.OPRSTAMP': {'business_description': 'Last-updated-by (operator ID).',
                                   'legacy_annotation': 'Last-updated-by (operator ID). Audit column, Values are '
                                                        'either a 6-digit zero-padded employee/user code (e.g. '
                                                        '000237  or the literal SYSTEM for batch-loaded records).',
                                   'semantic_role': 'audit'},
             'PYATNYER.PYABSENT': {'business_description': 'Absent flag for this attendance day.',
                                   'legacy_annotation': 'Absent flag for this attendance day.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['absent'],
                                   'value_semantics': {'0': 'not absent', '1': 'absent'}},
             'PYATNYER.PYATNDTE': {'business_description': 'Calendar date represented by this attendance row.',
                                   'legacy_annotation': 'Calendar date represented by this attendance row.',
                                   'semantic_role': 'date',
                                   'synonyms': ['attendance date'],
                                   'temporal_role': 'event_date'},
             'PYATNYER.PYCOMCDE': {'business_description': 'Company code.',
                                   'legacy_annotation': "Company code. Constant '200' across all rows referring to "
                                                        'ERA Infotech Limited.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYATNYER.PYDESCDE': {'business_description': 'Designation code, composite format.',
                                   'extended_annotation': 'Designation code, composite format. DG + '
                                                          'PYCODMAS.PYSOFCDE. E.g. DG032 → cross-references PYCODMAS '
                                                          '(PYHDRCDE=\'DG\', PYSOFCDE=\'032\') = "ASSTT. '
                                                          'PROGRAMMER." Always populated, always DG-prefixed.  JOIN '
                                                          'PATTERN — value is a concatenation of two PYCODMAS '
                                                          'columns. MUST join as: `JOIN PYCODMAS cm ON cm.PYHDRCDE '
                                                          '|| cm.PYSOFCDE ` = <alias>.<COLUMN>`',
                                   'legacy_annotation': 'Designation code, composite format. DG + PYCODMAS.PYSOFCDE. '
                                                        "E.g. DG032 → cross-references PYCODMAS (PYHDRCDE='DG', "
                                                        'PYSOFCDE=\'032\') = "ASSTT. PROGRAMMER." Always populated, '
                                                        'always DG-prefixed.  JOIN PATTERN — value is a '
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYATNYER.PYDIVCDE': {'business_description': 'Denormalized employee division code carried on '
                                                           'attendance rows.',
                                   'coverage_note': 'Not populated for the earliest attendance history; do not '
                                                    'assume coverage across all years.',
                                   'extended_annotation': 'Division code, composite format DV + PYCODMAS.PYSOFCDE. '
                                                          'Same 2019 cutoff and population rate as PYGRDCD1 (250,594 '
                                                          'rows, always DV-prefixed) — these two columns were '
                                                          'clearly added to the schema together.  JOIN PATTERN — '
                                                          'value is a concatenation of two PYCODMAS columns. MUST '
                                                          'join as: `JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE '
                                                          '` = <alias>.<COLUMN>`',
                                   'legacy_annotation': 'Denormalized employee division code carried on attendance '
                                                        'rows.',
                                   'semantic_role': 'code',
                                   'synonyms': ['attendance division', 'division'],
                                   'value_semantics': {'code_domain': 'DV'}},
             'PYATNYER.PYEARLEX': {'business_description': 'Early exit flag for this attendance day.',
                                   'legacy_annotation': 'Early exit flag for this attendance day.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['early exit'],
                                   'value_semantics': {'0': 'not early exit', '1': 'early exit'}},
             'PYATNYER.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code. 340 distinct employees.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYATNYER.PYEMPNAM': {'business_description': 'Employee full name, denormalized.',
                                   'legacy_annotation': 'Employee full name, denormalized. Data-quality note: 8 of '
                                                        '340 employees have more than one spelling/honorific variant '
                                                        'recorded for the same code (e.g. "Mrs. Hasina Akter" vs '
                                                        '"Hasina Akter", "Md. Ayub Ali" vs "Md. Iayub Ali")'},
             'PYATNYER.PYGRDCD1': {'business_description': 'Denormalized employee grade code carried on attendance '
                                                           'rows.',
                                   'coverage_note': 'Not populated for the earliest attendance history; do not '
                                                    'assume coverage across all years.',
                                   'extended_annotation': 'Grade/team code, composite format GR + PYCODMAS.PYSOFCDE '
                                                          '— the properly-coded replacement for the free-text '
                                                          'PYGRDCDE. Structurally NULL for all rows before 2019 '
                                                          "(column didn't exist yet / wasn't backfilled). All "
                                                          'GR-prefixed.  JOIN PATTERN — value is a concatenation of '
                                                          'two PYCODMAS columns. MUST join as: `JOIN PYCODMAS cm ON '
                                                          'cm.PYHDRCDE || cm.PYSOFCDE ` = <alias>.<COLUMN>`',
                                   'legacy_annotation': 'Denormalized employee grade code carried on attendance '
                                                        'rows.',
                                   'semantic_role': 'code',
                                   'synonyms': ['attendance grade'],
                                   'value_semantics': {'code_domain': 'GR'}},
             'PYATNYER.PYGRDCDE': {'business_description': 'Denormalized or free-text department/team description on '
                                                           'attendance rows; despite the physical name it is not a '
                                                           'reliable grade code.',
                                   'legacy_annotation': 'Denormalized or free-text department/team description on '
                                                        'attendance rows; despite the physical name it is not a '
                                                        'reliable grade code.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['attendance department', 'team']},
             'PYATNYER.PYHOLDAY': {'business_description': 'Holiday flag for this attendance day.',
                                   'legacy_annotation': 'Holiday flag for this attendance day.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['holiday'],
                                   'value_semantics': {'0': 'not holiday', '1': 'holiday'}},
             'PYATNYER.PYINTIME': {'business_description': 'Recorded clock-in timestamp.',
                                   'coverage_note': 'Time-of-day information is incomplete historically; earlier '
                                                    'records may contain the calendar date at midnight rather than a '
                                                    'genuine punch time.',
                                   'extended_annotation': 'Clock-in timestamp. Genuinely typed as DATE (holds '
                                                          "date+time), unlike PYATNLOG's text version. Data-quality "
                                                          'note: time-of-day granularity is inconsistent — 0% of '
                                                          'rows before 2019 carry an actual clock time (the value '
                                                          'equals the bare date, time defaults to midnight), and '
                                                          'even from 2019–2025 only 25–59% of rows per year have a '
                                                          'real time component. This points to at least two '
                                                          'different data-entry paths feeding this table — likely a '
                                                          'biometric/punch-clock integration (full timestamp) '
                                                          'alongside manual or batch-corrected entries (date only).',
                                   'legacy_annotation': 'Recorded clock-in timestamp.',
                                   'semantic_role': 'timestamp',
                                   'synonyms': ['clock in', 'in time'],
                                   'temporal_role': 'event_timestamp'},
             'PYATNYER.PYJOINDT': {'business_description': "Employee's date of joining, denormalized onto attendance "
                                                           'rows.',
                                   'legacy_annotation': "Employee's date of joining, denormalized onto attendance "
                                                        'rows.'},
             'PYATNYER.PYLATEFL': {'business_description': 'Late arrival flag for this attendance day.',
                                   'legacy_annotation': 'Late arrival flag for this attendance day.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['late arrival'],
                                   'value_semantics': {'0': 'not late arrival', '1': 'late arrival'}},
             'PYATNYER.PYONLEAV': {'business_description': 'On leave flag for this attendance day.',
                                   'legacy_annotation': 'On leave flag for this attendance day.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['on leave'],
                                   'value_semantics': {'0': 'not on leave', '1': 'on leave'}},
             'PYATNYER.PYOUTTIM': {'business_description': 'Recorded clock-out timestamp.',
                                   'coverage_note': 'Time-of-day information is incomplete historically; earlier '
                                                    'records may contain the calendar date at midnight rather than a '
                                                    'genuine punch time.',
                                   'extended_annotation': 'Clock-out timestamp. Genuinely typed as DATE (holds '
                                                          "date+time), unlike PYATNLOG's text version. Data-quality "
                                                          'note: time-of-day granularity is inconsistent — 0% of '
                                                          'rows before 2019 carry an actual clock time (the value '
                                                          'equals the bare date, time defaults to midnight), and '
                                                          'even from 2019–2025 only 25–59% of rows per year have a '
                                                          'real time component. This points to at least two '
                                                          'different data-entry paths feeding this table — likely a '
                                                          'biometric/punch-clock integration (full timestamp) '
                                                          'alongside manual or batch-corrected entries (date only).',
                                   'legacy_annotation': 'Recorded clock-out timestamp.',
                                   'semantic_role': 'timestamp',
                                   'synonyms': ['clock out', 'out time'],
                                   'temporal_role': 'event_timestamp'},
             'PYATNYER.PYPRESEN': {'business_description': 'Present flag for this attendance day.',
                                   'legacy_annotation': 'Present flag for this attendance day.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['present'],
                                   'value_semantics': {'0': 'not present', '1': 'present'}},
             'PYATNYER.TIMSTAMP': {'business_description': 'Last-updated-at timestamp.',
                                   'legacy_annotation': 'Last-updated-at timestamp. Audit column, paired with '
                                                        'OPRSTAMP.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYATTSDL.OPRSTAMP': {'business_description': 'Operating stamp created or inserted by employee.',
                                   'legacy_annotation': 'Operating stamp created or inserted by employee. Field '
                                                        'contains employee ID. Standard audit.',
                                   'semantic_role': 'audit'},
             'PYATTSDL.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. \tConstant '200' referring ton ERA Infotech "
                                                        'Ltd.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYATTSDL.PYENDDTE': {'business_description': 'End date of the schedule.',
                                   'legacy_annotation': 'End date of the schedule. Schedule Version Effective Date '
                                                        'Range. Version Effective Date Range\tThe date window this '
                                                        'specific set of shift times applies to. Non-overlapping, '
                                                        'sequential per schedule code — a clean effective-dated '
                                                        'history.'},
             'PYATTSDL.PYENDTIM': {'business_description': 'End timestamp of schedule timestamp.',
                                   'legacy_annotation': 'End timestamp of schedule timestamp. Stored as HHMM text '
                                                        '(e.g. "0930", "1830"), not a native time type.'},
             'PYATTSDL.PYLATTIM': {'business_description': 'Late-Arrival Cutoff Time.',
                                   'legacy_annotation': 'Late-Arrival Cutoff Time. Late time of grace period.  The '
                                                        'threshold time after which a punch counts as "late" — '
                                                        'usually just a few minutes after PYSTRTIM (e.g. start 0930, '
                                                        'late cutoff 0941), giving employees a small grace window.'},
             'PYATTSDL.PYSDLCDE': {'business_description': 'Schedule Code.',
                                   'legacy_annotation': 'Schedule Code. Shift/schedule code. Regular schedule '
                                                        "example 'SC001' - General/Regular attendance schedule, "
                                                        "'SC002' - Morning Shift', 'SC003'- Evening shift, for "
                                                        'service engineers.'},
             'PYATTSDL.PYSFTFLG': {'business_description': 'Shift Flag.',
                                   'legacy_annotation': 'Shift Flag. Empty in our case since there no shifts in this '
                                                        'office.'},
             'PYATTSDL.PYSTRDTE': {'business_description': 'Start date of schedule.',
                                   'legacy_annotation': 'Start date of schedule. Schedule Version Effective Date '
                                                        'Range. Version Effective Date Range\tThe date window this '
                                                        'specific set of shift times applies to. Non-overlapping, '
                                                        'sequential per schedule code — a clean effective-dated '
                                                        'history.'},
             'PYATTSDL.PYSTRTIM': {'business_description': 'Start time of schedule timestamp.',
                                   'legacy_annotation': 'Start time of schedule timestamp. Shift Start.  Stored as '
                                                        'HHMM text (e.g. "0930", "1830"), not a native time type.'},
             'PYATTSDL.PYVLDFLG': {'business_description': 'Valid/Active Flag.',
                                   'legacy_annotation': "Valid/Active Flag. Validation Flag 'Y' is for valid, 'N' is "
                                                        'for invalid.'},
             'PYATTSDL.TIMSTAMP': {'business_description': 'When the schedule was created.',
                                   'legacy_annotation': 'When the schedule was created. Timestamp Date and time. '
                                                        'Standard audit',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYATTSFT.OPRSTAMP': {'business_description': 'Who created the entry in this table.',
                                   'legacy_annotation': 'Who created the entry in this table. Can be employee ID or '
                                                        'reserved words such as SYSTEM.',
                                   'semantic_role': 'audit'},
             'PYATTSFT.PYATTDTE': {'business_description': 'Attendance/Assignment Date.',
                                   'legacy_annotation': 'Attendance/Assignment Date. Attendance date in timestamp, '
                                                        'the specific day this shift assignment applies to.'},
             'PYATTSFT.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. '200' small '100' legacy set (121 rows).",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYATTSFT.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code. Employee identifier for the attendance '
                                                        'record.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYATTSFT.PYENDTIM': {'business_description': 'Clock‑out attendance punch out time recorded for the '
                                                           'employee.',
                                   'legacy_annotation': 'Clock‑out attendance punch out time recorded for the '
                                                        'employee.'},
             'PYATTSFT.PYLATTIM': {'business_description': 'Cut-off time to be considered as late.',
                                   'legacy_annotation': 'Cut-off time to be considered as late.'},
             'PYATTSFT.PYSDLCDE': {'business_description': 'Assigned Schedule Code.',
                                   'legacy_annotation': 'Assigned Schedule Code. Which shift code: SC002 (morning) '
                                                        'and SC003 (evening) — exclusively these two.'},
             'PYATTSFT.PYSFTFLG': {'business_description': 'Shift-Assignment Fla.',
                                   'legacy_annotation': "Shift-Assignment Fla. By default 'Y'."},
             'PYATTSFT.PYSTRTIM': {'business_description': 'Clock‑in attendance in time recorded for the employee.',
                                   'legacy_annotation': 'Clock‑in attendance in time recorded for the employee.'},
             'PYATTSFT.TIMSTAMP': {'business_description': 'When the data was inserted in timestamp.',
                                   'legacy_annotation': 'When the data was inserted in timestamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYBNSDTL.OPRSTAMP': {'business_description': 'Timestamp of operation.',
                                   'legacy_annotation': 'Timestamp of operation.',
                                   'semantic_role': 'audit'},
             'PYBNSDTL.PYBNSAMT': {'business_description': 'Bonus amount.', 'legacy_annotation': 'Bonus amount.'},
             'PYBNSDTL.PYBNSCDE': {'business_description': 'Bonus type code — ER017 (the standard/recurring bonus, '
                                                           'likely Festival Bonus) or ER018 (a distinct bonus type '
                                                           'that also finalizes PYBNSGRD eligibility on posting).',
                                   'legacy_annotation': 'Bonus type code — ER017 (the standard/recurring bonus, '
                                                        'likely Festival Bonus) or ER018 (a distinct bonus type that '
                                                        'also finalizes PYBNSGRD eligibility on posting). Both '
                                                        'ER-prefixed → PYCODMAS.'},
             'PYBNSDTL.PYBNSMON': {'business_description': 'Bonus cycle month (2-digit month).',
                                   'legacy_annotation': 'Bonus cycle month (2-digit month).'},
             'PYBNSDTL.PYBNSYRS': {'business_description': 'Bonus cycle year (4-digit year).',
                                   'legacy_annotation': 'Bonus cycle year (4-digit year).'},
             'PYBNSDTL.PYCOMCDE': {'business_description': "Company code — '200' (83%), '100' (10%), '001' (7%, a "
                                                           'legacy code seen before in PYCODMAS/PYCSTALL, not '
                                                           'flagged as corrupt).',
                                   'legacy_annotation': "Company code — '200' (83%), '100' (10%), '001' (7%, a "
                                                        'legacy code seen before in PYCODMAS/PYCSTALL, not flagged '
                                                        'as corrupt).',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYBNSDTL.PYCURBAS': {'business_description': 'Current base pay reference used for the bonus '
                                                           'calculation.',
                                   'legacy_annotation': 'Current base pay reference used for the bonus calculation.'},
             'PYBNSDTL.PYDESCDE': {'business_description': "Employee's designation at time of bonus, DG-prefixed → "
                                                           'PYCODMAS.',
                                   'legacy_annotation': "Employee's designation at time of bonus, DG-prefixed → "
                                                        'PYCODMAS.'},
             'PYBNSDTL.PYEMPCDE': {'business_description': 'Employee code → PYEMPMAS.',
                                   'legacy_annotation': 'Employee code → PYEMPMAS.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYBNSDTL.PYNOBASC': {'business_description': 'Bonus multiplier (number of basic-salary units).',
                                   'legacy_annotation': 'Bonus multiplier (number of basic-salary units). E.g., 1.0 '
                                                        '(full bonus) or 0.2 (prorated).'},
             'PYBNSDTL.PYPOSTBY': {'business_description': 'Operator who posted the bonus.',
                                   'legacy_annotation': 'Operator who posted the bonus.'},
             'PYBNSDTL.PYPSTDTE': {'business_description': 'Date the record was posted.',
                                   'legacy_annotation': 'Date the record was posted.'},
             'PYBNSDTL.PYPSTFLG': {'business_description': 'Posted flag.',
                                   'legacy_annotation': 'Posted flag. Y/N values that trigger the PYSUMOTH/PYCSTALL '
                                                        'propagation.'},
             'PYBNSDTL.PYPSTSTS': {'business_description': 'Posting status.', 'legacy_annotation': 'Posting status.'},
             'PYBNSDTL.PYTAXFLG': {'business_description': 'Tax applicability flag, Y/N values.',
                                   'legacy_annotation': 'Tax applicability flag, Y/N values.'},
             'PYBNSDTL.PYTSTAMP': {'business_description': 'Operator Stamp.',
                                   'legacy_annotation': 'Operator Stamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYCMPDEF.COMPCODE': {'business_description': "Company code, constant '200'.",
                                   'legacy_annotation': "Company code, constant '200'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYCMPDEF.OPRSTAMP': {'business_description': 'Operator Stamp.',
                                   'legacy_annotation': 'Operator Stamp.',
                                   'semantic_role': 'audit'},
             'PYCMPDEF.PYAMOUNT': {'business_description': 'Flat monetary amount for this component under this rule '
                                                           '— genuinely varied (1 to 140,000).',
                                   'legacy_annotation': 'Flat monetary amount for this component under this rule — '
                                                        'genuinely varied (1 to 140,000).'},
             'PYCMPDEF.PYDGSCDE': {'business_description': 'Designation code, DG-prefixed composite → PYCODMAS.',
                                   'legacy_annotation': 'Designation code, DG-prefixed composite → PYCODMAS.'},
             'PYCMPDEF.PYEFFDTE': {'business_description': 'Effective date of this pay-structure version — multiple '
                                                           'dated versions exist per rule/designation as the '
                                                           'structure gets revised over time.',
                                   'legacy_annotation': 'Effective date of this pay-structure version — multiple '
                                                        'dated versions exist per rule/designation as the structure '
                                                        'gets revised over time.'},
             'PYCMPDEF.PYERNCDE': {'business_description': 'Earning component code, always ER-prefixed → PYCODMAS '
                                                           "PYHDRCDE='ER'.",
                                   'legacy_annotation': 'Earning component code, always ER-prefixed → PYCODMAS '
                                                        "PYHDRCDE='ER'. This table only defines earning components, "
                                                        'never deductions.'},
             'PYCMPDEF.PYPERCEN': {'business_description': 'Percentage-based alternative to PYAMOUNT.',
                                   'legacy_annotation': 'Percentage-based alternative to PYAMOUNT.'},
             'PYCMPDEF.RULECODE': {'business_description': 'Pay-scale rule identifier — groups designations into one '
                                                           'of 16 compensation structures.',
                                   'legacy_annotation': 'Pay-scale rule identifier — groups designations into one of '
                                                        '16 compensation structures.'},
             'PYCMPDEF.TIMSTAMP': {'business_description': 'Operator timestamp.',
                                   'legacy_annotation': 'Operator timestamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYCODMAS.AUTHSECU': {'business_description': 'Numeric authorization security level.',
                                   'legacy_annotation': 'Numeric authorization security level. Empty Column.'},
             'PYCODMAS.PRVLEVCD': {'business_description': 'Five‑character "Previous Level Code".',
                                   'legacy_annotation': 'Five‑character "Previous Level Code". District categories '
                                                        '(PYHDRCDE = DK, KL, RJ, SL): repurposed to store what '
                                                        'appear to be Bangladesh postal/ZIP codes (e.g. Dhaka=1000, '
                                                        'Munshiganj=1001) — name is misleading; this is not about '
                                                        'org levels in this category.'},
             'PYCODMAS.PYACUFLG': {'business_description': 'Single‑character accumulation flag.',
                                   'legacy_annotation': 'Single‑character accumulation flag. PYHDRCDE = LV: Y only '
                                                        'for Annual Leave — can this leave type be '
                                                        'accumulated/carried forward year to year. Matches PYLMACCM '
                                                        'being populated for the same rows.'},
             'PYCODMAS.PYAMOUNT': {'business_description': 'Numeric amount value.',
                                   'extended_annotation': 'Numeric amount value. Generic numeric payload slot. '
                                                          'PYHDRCDE =  DG: designation hierarchy rank (0=highest). '
                                                          'PYHDRCDE = GA: grade-point score. PYHDRCDE = OV: '
                                                          'performance-rating percentage. PYHDRCDE = SU: acceptance '
                                                          'ratio. PYHDRCDE = DS: foreign posting monthly allowance '
                                                          '(likely AED, unconfirmed currency). PYHDRCDE = LV/LT: '
                                                          'leave day count.',
                                   'legacy_annotation': 'Numeric amount value. Generic numeric payload slot. '
                                                        'PYHDRCDE =  DG: designation hierarchy rank (0=highest). '
                                                        'PYHDRCDE = GA: grade-point score. PYHDRCDE = OV: '
                                                        'performance-rating percentage. PYHDRCDE = SU: acceptance '
                                                        'ratio. PYHDRCDE = DS: foreign posting monthly allowance '
                                                        '(likely AED, unconfirmed currency). PYHDRCDE = LV/LT: leave '
                                                        'day count.'},
             'PYCODMAS.PYAPPFLG': {'business_description': 'Single‑character approval flag.',
                                   'extended_annotation': 'Single‑character approval flag. \tGeneric '
                                                          '"Applicable/Approved Flag". PYHDRCDE = LV/LT: mostly A '
                                                          '(Applicable) or F (Female-only — confirmed: Maternity '
                                                          'Leave rows = F, all others = A). PYHDRCDE = DS: constant '
                                                          'E (likely "Eligible"). Interpretation: general '
                                                          'applicability/eligibility flag, specific letter code '
                                                          'meaning varies by category.',
                                   'legacy_annotation': 'Single‑character approval flag. \tGeneric '
                                                        '"Applicable/Approved Flag". PYHDRCDE = LV/LT: mostly A '
                                                        '(Applicable) or F (Female-only — confirmed: Maternity Leave '
                                                        'rows = F, all others = A). PYHDRCDE = DS: constant E '
                                                        '(likely "Eligible"). Interpretation: general '
                                                        'applicability/eligibility flag, specific letter code '
                                                        'meaning varies by category.'},
             'PYCODMAS.PYASBFLG': {'business_description': 'Single‑character ASB flag.',
                                   'legacy_annotation': 'Single‑character ASB flag. Seen as Y/N in   PYHDRCDE = '
                                                        'DD/ER — likely "is this component affected by employee '
                                                        'absence".'},
             'PYCODMAS.PYATNEFF': {'business_description': 'Single‑character attendance effective flag.',
                                   'legacy_annotation': 'Single‑character attendance effective flag. PYHDRCDE = LT '
                                                        '(Leave Type): Y/N — does this leave type affect/count '
                                                        'against attendance calculations.'},
             'PYCODMAS.PYCODDES': {'business_description': 'Human-readable business label of the code.',
                                   'legacy_annotation': 'Human-readable business label of the code.',
                                   'semantic_role': 'label',
                                   'synonyms': ['code description', 'code label', 'lookup description']},
             'PYCODMAS.PYCOMCDE': {'business_description': 'Lookup-master namespace or company code.',
                                   'legacy_annotation': 'Lookup-master namespace or company code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['lookup company', 'lookup namespace'],
                                   'value_semantics': {'default_lookup_namespace': '999'}},
             'PYCODMAS.PYCOSTCN': {'business_description': 'Stores short codes for mostly institutions, educational '
                                                           'or otherwise ( CML, KUT, etc), loans, some leaves (e.g., '
                                                           'CL003), designation with category (e.g., CT001, CT002, '
                                                           'CT003), subject (EL4 for masters in philosophy '
                                                           'indicating education...',
                                   'extended_annotation': 'Stores short codes for mostly institutions, educational '
                                                          'or otherwise ( CML, KUT, etc), loans, some leaves (e.g.,  '
                                                          'CL003), designation with category (e.g., CT001, CT002, '
                                                          'CT003), subject (EL4 for masters in philosophy indicating '
                                                          'education level 4, while EL1 is education level 1),  '
                                                          'division (Software Enhancement and maintenance is '
                                                          'represented as G). Refer to columns '
                                                          "'PYCODDES','PYSOFCDE', and 'PYHDRCDE' to map.",
                                   'legacy_annotation': 'Stores short codes for mostly institutions, educational or '
                                                        'otherwise ( CML, KUT, etc), loans, some leaves (e.g.,  '
                                                        'CL003), designation with category (e.g., CT001, CT002, '
                                                        'CT003), subject (EL4 for masters in philosophy indicating '
                                                        'education level 4, while EL1 is education level 1),  '
                                                        'division (Software Enhancement and maintenance is '
                                                        "represented as G). Refer to columns 'PYCODDES','PYSOFCDE', "
                                                        "and 'PYHDRCDE' to map."},
             'PYCODMAS.PYCRSCOD': {'business_description': 'Five‑character Cross-Reference Code.',
                                   'legacy_annotation': 'Five‑character Cross-Reference Code. PYHDRCDE = LV/LT  '
                                                        'points to the paired Leave/Leave-Type code; PYHDRCDE = DS '
                                                        'points to the ER earning code that pays the allowance. This '
                                                        'is a genuine cross-category reference field.'},
             'PYCODMAS.PYDOPPRO': {'business_description': "Status code indicating active as 'Y' and inactive as 'N' "
                                                           'for .',
                                   'legacy_annotation': "Status code indicating active as 'Y' and inactive as 'N' "
                                                        "for . Other codes such as 'O' and 'A' are also present."},
             'PYCODMAS.PYEMPCLS': {'business_description': 'Five‑character employee class code.',
                                   'legacy_annotation': 'Five‑character employee class code. Values range between '
                                                        '001-017 for different educational institutions  PYHDRCDE = '
                                                        'IN. For  PYHDRCDE = LT, values are  TY000 and TY001.'},
             'PYCODMAS.PYENCFLG': {'business_description': 'Single‑character Encashment Flag.',
                                   'legacy_annotation': 'Single‑character Encashment Flag. PYHDRCDE = LV: Y only for '
                                                        'Annual Leave — can this leave type be encashed (paid out in '
                                                        'lieu), a standard HR practice for earned/annual leave.'},
             'PYCODMAS.PYERINCL': {'business_description': 'Single‑character Earning-Inclusion" flag.',
                                   'legacy_annotation': 'Single‑character Earning-Inclusion" flag. Seen as A, D, N '
                                                        'across PYHDRCDE = DD/ER/LV — likely inclusion status in '
                                                        'payroll earning calculation.'},
             'PYCODMAS.PYESBFAC': {'business_description': 'PYHDRCDE = ES.',
                                   'legacy_annotation': 'PYHDRCDE = ES. Numeric factor applied to base earnings  the '
                                                        'multiplier/factor applied within that service-year slab for '
                                                        'gratuity computation.'},
             'PYCODMAS.PYESBREQ': {'business_description': 'End-of-Service-Benefit (gratuity) Required Flag.',
                                   'legacy_annotation': 'End-of-Service-Benefit (gratuity) Required Flag. Populated '
                                                        'only when PYHDRCDE = LV: Y only for Annual Leave, N for the '
                                                        'rest.'},
             'PYCODMAS.PYESBRPF': {'business_description': 'Numeric rate factor for base earnings.',
                                   'legacy_annotation': 'Numeric rate factor for base earnings. Empty Column.'},
             'PYCODMAS.PYESBSFR': {'business_description': 'PYHDRCDE = ES.',
                                   'extended_annotation': 'PYHDRCDE = ES. Indicates termination types of gratuity. '
                                                          'If anyone resigns between a particular time period, what '
                                                          'gratuity they might be getting. Service-year slab '
                                                          'boundaries for gratuity/End-of-Service-Benefit '
                                                          'calculation tiers (e.g. "1 to 3 years", "3 to 5 years").',
                                   'legacy_annotation': 'PYHDRCDE = ES. Indicates termination types of gratuity. If '
                                                        'anyone resigns between a particular time period, what '
                                                        'gratuity they might be getting. Service-year slab '
                                                        'boundaries for gratuity/End-of-Service-Benefit calculation '
                                                        'tiers (e.g. "1 to 3 years", "3 to 5 years").'},
             'PYCODMAS.PYESBSTO': {'business_description': 'PYHDRCDE = ES.',
                                   'legacy_annotation': 'PYHDRCDE = ES. Numeric base earnings amount to'},
             'PYCODMAS.PYFIGURE': {'business_description': 'Single‑character figure flag.',
                                   'legacy_annotation': 'Single‑character figure flag.   PYHDRCDE = LV: whether this '
                                                        'leave type counts toward attendance/leave figures in '
                                                        'reports (Y for Casual/Annual/Medical/Compassionate leave, N '
                                                        'for the rest).'},
             'PYCODMAS.PYFIXVAR': {'business_description': 'Single‑character flag indicating fixed or variable '
                                                           'status.',
                                   'legacy_annotation': 'Single‑character flag indicating fixed or variable '
                                                        'status. \tFixed vs Variable indicator —  PYHDRCDE = DD/ER '
                                                        'rows use F (Fixed, e.g. Basic Salary, House Rent) vs V '
                                                        '(Variable, e.g. Overtime Payment, Festival Bonus).'},
             'PYCODMAS.PYGLWOPR': {'business_description': 'Single‑character GL work order flag',
                                   'legacy_annotation': 'Single‑character GL work order flag'},
             'PYCODMAS.PYHDRCDE': {'business_description': 'Discriminator identifying which business code domain '
                                                           'this lookup row belongs to.',
                                   'legacy_annotation': 'Discriminator identifying which business code domain this '
                                                        'lookup row belongs to.',
                                   'semantic_role': 'code',
                                   'synonyms': ['code domain', 'code category', 'header code']},
             'PYCODMAS.PYHEADER': {'business_description': '120‑character header description.',
                                   'extended_annotation': '120‑character header description. Generic secondary '
                                                          'label. PYHDRCDE = DG/LV: short abbreviation/mnemonic code '
                                                          "for the row's description, distinct from the full-text "
                                                          'PYCODDES (e.g. Designation "SENIOR EXECUTIVE OFFICER" → '
                                                          'SEO; Leave "MATERNITY LEAVE WITH FULL PAY" → MLFP). '
                                                          'Likely used for report headers, payslip labels, or ID '
                                                          "badges where the full description won't fit.",
                                   'legacy_annotation': '120‑character header description. Generic secondary label. '
                                                        'PYHDRCDE = DG/LV: short abbreviation/mnemonic code for the '
                                                        "row's description, distinct from the full-text PYCODDES "
                                                        '(e.g. Designation "SENIOR EXECUTIVE OFFICER" → SEO; Leave '
                                                        '"MATERNITY LEAVE WITH FULL PAY" → MLFP). Likely used for '
                                                        'report headers, payslip labels, or ID badges where the full '
                                                        "description won't fit."},
             'PYCODMAS.PYIATACD': {'business_description': 'PYHDRCDE = DG: repurposed to hold the numeric suffix of '
                                                           'the employee category (01/02/03, matching '
                                                           'CT001/CT002/CT003) — not actually an IATA code in this '
                                                           'category.',
                                   'legacy_annotation': 'PYHDRCDE = DG: repurposed to hold the numeric suffix of the '
                                                        'employee category (01/02/03, matching CT001/CT002/CT003) — '
                                                        'not actually an IATA code in this category.'},
             'PYCODMAS.PYLENFAC': {'business_description': 'Empty column.', 'legacy_annotation': 'Empty column.'},
             'PYCODMAS.PYLEVGAP': {'business_description': 'Three‑digit "Leave Gap" — minimum gap required between '
                                                           'two instances of this leave type, in days.',
                                   'legacy_annotation': 'Three‑digit\t"Leave Gap" — minimum gap required between two '
                                                        'instances of this leave type, in days. Always 0 in this '
                                                        'sample (not actively used for any category present here). '
                                                        'Empty column.'},
             'PYCODMAS.PYLMACCM': {'business_description': 'PYHDRCDE = LV/LT: Maximum days that can be '
                                                           'accumulated/carried forward (e.g.',
                                   'extended_annotation': 'PYHDRCDE  = LV/LT: Maximum days that can be '
                                                          'accumulated/carried forward (e.g. Annual Leave = 5, '
                                                          'Maternity = 120, Medical = 3). This is the maximum number '
                                                          'of days a leave can be taken consecutively (e.g., for '
                                                          'annual leave I can take a maximum of 5 days of '
                                                          'consecutive holiday).',
                                   'legacy_annotation': 'PYHDRCDE  = LV/LT: Maximum days that can be '
                                                        'accumulated/carried forward (e.g. Annual Leave = 5, '
                                                        'Maternity = 120, Medical = 3). This is the maximum number '
                                                        'of days a leave can be taken consecutively (e.g., for '
                                                        'annual leave I can take a maximum of 5 days of consecutive '
                                                        'holiday).'},
             'PYCODMAS.PYNHOURS': {'business_description': 'PYHDRCDE = LV: repurposed to store percentage of pay '
                                                           'during leave (100, 50, 0) — not hours at all in this '
                                                           'category, another clear name/usage mismatch.',
                                   'legacy_annotation': 'PYHDRCDE = LV: repurposed to store percentage of pay during '
                                                        'leave (100, 50, 0) — not hours at all in this category, '
                                                        'another clear name/usage mismatch. This is percentage of '
                                                        'pay during leave (100/50/0)'},
             'PYCODMAS.PYOSTAMP': {'business_description': 'Six‑character overtime stamp.',
                                   'legacy_annotation': 'Six‑character overtime stamp. Audit column — free-text '
                                                        'short user identifier (e.g. SYSTEM, TANVER, KHALEQ) of '
                                                        'whoever last touched the row.',
                                   'semantic_role': 'audit'},
             'PYCODMAS.PYOTALIM': {'business_description': 'Overtime Amount Limit.',
                                   'extended_annotation': 'Overtime Amount Limit. PYHDRCDE = OV (Overall Rating): '
                                                          'numeric rating scale value (1–5). PYHDRCDE = SU: a '
                                                          'tolerance/acceptance ratio (0–1.02). PYHDRCDE  =  LT '
                                                          '(Leave Type): annual day entitlement (e.g. Annual=30, '
                                                          'Casual=3 — note: one row, Maternity, has a nonsensical '
                                                          '-119, likely a data-entry error.',
                                   'legacy_annotation': 'Overtime Amount Limit. PYHDRCDE = OV (Overall Rating): '
                                                        'numeric rating scale value (1–5). PYHDRCDE = SU: a '
                                                        'tolerance/acceptance ratio (0–1.02). PYHDRCDE  =  LT (Leave '
                                                        'Type): annual day entitlement (e.g. Annual=30, Casual=3 — '
                                                        'note: one row, Maternity, has a nonsensical -119, likely a '
                                                        'data-entry error.'},
             'PYCODMAS.PYOTFLAG': {'business_description': 'Single‑character overtime flag.',
                                   'legacy_annotation': 'Single‑character overtime flag. Empty column.'},
             'PYCODMAS.PYOTHLIM': {'business_description': 'Only used for leaves (PYHDRCDE = LT), overtime (PYHDRCDE '
                                                           '= OT) and deduction code (PYHDRCDE = DD).',
                                   'extended_annotation': 'Only used for leaves (PYHDRCDE = LT), overtime (PYHDRCDE  '
                                                          '= OT)  and deduction code (PYHDRCDE  = DD). 100 for '
                                                          'benevolent fund deduction, indicating how much money '
                                                          'should be deducted (i.e., 100 taka deducted). Stores '
                                                          'values 2 and 3 for leave indicating how many times a '
                                                          'leave limit can be taken.',
                                   'legacy_annotation': 'Only used for leaves (PYHDRCDE = LT), overtime (PYHDRCDE  = '
                                                        'OT)  and deduction code (PYHDRCDE  = DD). 100 for '
                                                        'benevolent fund deduction, indicating how much money should '
                                                        'be deducted (i.e., 100 taka deducted). Stores values 2 and '
                                                        '3 for leave indicating how many times a leave limit can be '
                                                        'taken.'},
             'PYCODMAS.PYOTPFAC': {'business_description': "Only for 'GA' in column 'PYDHDRCDE' referring scores "
                                                           "between 1-4 from column 'PYOTYRFAC'.",
                                   'legacy_annotation': "Only for 'GA' in column 'PYDHDRCDE' referring scores "
                                                        "between 1-4 from column 'PYOTYRFAC'."},
             'PYCODMAS.PYOTPLIM': {'business_description': "Another limit like 'PYOTHLIM' of values 0, 1, 1.5 for "
                                                           'benevolent fund deduction (PYHDRCDE = DD), over-time '
                                                           'normal day (PYHDRCDE = OT) , over-time holiday (PYHDRCDE '
                                                           '= OT).',
                                   'legacy_annotation': "Another limit like 'PYOTHLIM' of values 0, 1, 1.5 for "
                                                        'benevolent fund deduction (PYHDRCDE = DD), over-time normal '
                                                        'day (PYHDRCDE = OT) , over-time holiday (PYHDRCDE  = OT).'},
             'PYCODMAS.PYOTRFAC': {'business_description': 'Numeric column storing points from grades in the column '
                                                           "'PYCODDES' usually between 1-4.",
                                   'extended_annotation': 'Numeric column storing points from grades in the column '
                                                          "'PYCODDES' usually between 1-4. Earning deduction showing "
                                                          "percentage of deduction depending on 'DD' and 'ER' value "
                                                          "on 'PYHDRCDE' column usually between 10-40. Also stores "
                                                          "appraisal value based on column 'PYHDRCDE' if column "
                                                          "value is 'PG' and 'PYCODDES' is AVERAGE, GOOD, VERY GOOD. "
                                                          '100 for festival bonus, leave fare assistance, gratuity '
                                                          'leave.',
                                   'legacy_annotation': 'Numeric column storing points from grades in the column '
                                                        "'PYCODDES' usually between 1-4. Earning deduction showing "
                                                        "percentage of deduction depending on 'DD' and 'ER' value on "
                                                        "'PYHDRCDE' column usually between 10-40. Also stores "
                                                        "appraisal value based on column 'PYHDRCDE' if column value "
                                                        "is 'PG' and 'PYCODDES' is AVERAGE, GOOD, VERY GOOD. 100 for "
                                                        'festival bonus, leave fare assistance, gratuity leave.'},
             'PYCODMAS.PYPDDAYS': {'business_description': 'PYHDRCDE = DS (Foreign posting destinations): '
                                                           'rotation/tour period in days (365 or 730 — i.e.',
                                   'legacy_annotation': 'PYHDRCDE = DS (Foreign posting destinations): rotation/tour '
                                                        'period in days (365 or 730 — i.e. 1 or 2-year postings). '
                                                        'Stores maximum how many days one person can go abroad and '
                                                        'stay there (most values are 365) for abu dhabi-beirut-abu '
                                                        'dhabi.'},
             'PYCODMAS.PYPERCNT': {'business_description': 'Single‑character percent count flag.',
                                   'legacy_annotation': 'Single‑character percent count flag. Empty column.'},
             'PYCODMAS.PYPRONPS': {'business_description': 'Single‑character payroll pronoun usage flag.',
                                   'legacy_annotation': 'Single‑character payroll pronoun usage flag. Seen as  Y/N '
                                                        'constant per-row within PYHDRCDE = DD/ER categories — '
                                                        'likely "Prorate on New/Partial Salary" flag.'},
             'PYCODMAS.PYPRORTD': {'business_description': 'Single‑character prior overtime days flag.',
                                   'legacy_annotation': 'Single‑character prior overtime days flag.  PYHDRCDE = LV: '
                                                        'values T or S — likely Pro-rate basis: T = Time-based, S = '
                                                        'Service-based.'},
             'PYCODMAS.PYRATEDD': {'business_description': "Single‑character rated days indicator 'Y' or 'N' only "
                                                           'populated for a couple of PYHDRCDE = ER earning codes '
                                                           '(Gratuity, LFA), and PYHDRCDE = LT leave codes.',
                                   'legacy_annotation': "Single‑character rated days indicator 'Y' or 'N' \tonly "
                                                        'populated for a couple of  PYHDRCDE = ER earning codes '
                                                        '(Gratuity, LFA), and  PYHDRCDE = LT leave codes.'},
             'PYCODMAS.PYRECSEQ': {'business_description': 'Three‑digit record sequence number.',
                                   'legacy_annotation': 'Three‑digit record sequence number. Empty column.'},
             'PYCODMAS.PYRTDNON': {'business_description': 'Single‑character return‑to‑day non flag.',
                                   'legacy_annotation': 'Single‑character return‑to‑day non flag. Y/N flag seen in '
                                                        'PYHDRCDE = DD/ER, correlates with Fixed(F)-type pay '
                                                        'components.'},
             'PYCODMAS.PYSOFCDE': {'business_description': 'Subcode within the code domain identified by PYHDRCDE.',
                                   'extended_annotation': 'Sub Code. The actual code value within a PYHDRCDE '
                                                          'category (e.g. designation code, district code, leave '
                                                          "code). Together with PYCOMCDE+PYHDRCDE forms the table's "
                                                          'unique key. Column that stores all the short codes for '
                                                          'the organization. Can be 3 digit numeric, 4 digit '
                                                          'numeric, string, etc. Variable.',
                                   'legacy_annotation': 'Subcode within the code domain identified by PYHDRCDE.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['subcode', 'lookup code']},
             'PYCODMAS.PYTEAMTY': {'business_description': 'Five‑character team type code.',
                                   'legacy_annotation': "Five‑character team type code. Values are 'A' , 'B' and "
                                                        "'N'."},
             'PYCODMAS.PYTPAPPL': {'business_description': 'Single‑character type application flag.',
                                   'legacy_annotation': 'Single‑character type application flag.  PYHDRCDE = LV/LT.  '
                                                        'Y for paternity leave, bereavement leave, annual leave, '
                                                        'medical leave, annual leave, medical leave.'},
             'PYCODMAS.PYTSTAMP': {'business_description': 'Timestamp of record creation.',
                                   'legacy_annotation': 'Timestamp of record creation. Last-Updated-At timestamp. '
                                                        'Audit column, paired with PYOSTAMP. Populated on every row '
                                                        '(NOT NULL), so this table has full audit coverage even '
                                                        'though it lacks a "created at" equivalent.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYCODMAS.PYVEHREG': {'business_description': 'Ten‑character vehicle registration code.',
                                   'legacy_annotation': 'Ten‑character vehicle registration code. Empty Column, '
                                                        'almost certainly used for a car-loan/vehicle-allowance '
                                                        'category.'},
             'PYCODMAS.PYYRLATN': {'business_description': 'Yearly [Rate] — Latest/Annual Total used together with '
                                                           'PYYRLORG.',
                                   'legacy_annotation': 'Yearly [Rate] — Latest/Annual Total used together with '
                                                        'PYYRLORG. PYHDRCDE = LV: appears to be an annual cap/reset '
                                                        'threshold in days (18 for Annual Leave, 365/999 as "no real '
                                                        'annual cap" sentinels for lump-sum leave types).'},
             'PYCODMAS.PYYRLORG': {'business_description': 'Numeric yearly overtime amount.',
                                   'extended_annotation': 'Numeric yearly overtime amount. PYHDRCDE = LV: looks like '
                                                          'the entitlement or monthly accrual rate (Annual Leave = 1 '
                                                          '[≈1.5 days/month accrual], Casual = 10, Medical = 14, '
                                                          'Maternity = 120) — these closely match typical Bangladesh '
                                                          'labor-law leave entitlements, which supports this '
                                                          'reading.',
                                   'legacy_annotation': 'Numeric yearly overtime amount. PYHDRCDE = LV: looks like '
                                                        'the entitlement or monthly accrual rate (Annual Leave = 1 '
                                                        '[≈1.5 days/month accrual], Casual = 10, Medical = 14, '
                                                        'Maternity = 120) — these closely match typical Bangladesh '
                                                        'labor-law leave entitlements, which supports this reading.'},
             'PYCSTALL.PYAMOUNT': {'business_description': 'Amount of the payroll component for the employee and '
                                                           'payroll month.',
                                   'legacy_annotation': 'Amount of the payroll component for the employee and '
                                                        'payroll month.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['payroll amount', 'component amount'],
                                   'unit': 'BDT'},
             'PYCSTALL.PYATNFLG': {'business_description': 'Payroll processing frequency flag.',
                                   'legacy_annotation': "Payroll processing frequency flag. Constant 'M' across "
                                                        'every row — almost certainly "Monthly" (as opposed to some '
                                                        "other cadence like weekly/daily that this company's payroll "
                                                        "doesn't use, or that isn't present in this particular "
                                                        'export).'},
             'PYCSTALL.PYCATCDE': {'business_description': 'Legacy category or code field whose exact business role '
                                                           'in PYCSTALL is not sufficiently verified for '
                                                           'employee-category or department analysis.',
                                   'extended_annotation': 'Do not substitute this field for PYEMPMAS.PYCATCDE when '
                                                          'the user asks for employee category.',
                                   'legacy_annotation': 'Legacy category or code field whose exact business role in '
                                                        'PYCSTALL is not sufficiently verified for employee-category '
                                                        'or department analysis. Do not substitute this field for '
                                                        'PYEMPMAS.PYCATCDE when the user asks for employee category.',
                                   'semantic_role': 'code',
                                   'synonyms': ['legacy category code']},
             'PYCSTALL.PYCOMCDE': {'business_description': 'Company or legal-entity code on the payroll row.',
                                   'extended_annotation': "Company code. Dominant value '200' — same ERA InfoTech "
                                                          'tenant identified across all prior tables). A small '
                                                          "number of rows carry older/alternate codes ('100', '001', "
                                                          "'002', '111') concentrated in earlier years (2008–2014) — "
                                                          "likely the company's own internal code was renumbered to "
                                                          "'200' at some point and these are leftover historical "
                                                          "values from before that change. One value, 'err' (5 rows, "
                                                          'all employee 000189, all 2019), is a literal '
                                                          'data-corruption artifact',
                                   'legacy_annotation': 'Company or legal-entity code on the payroll row.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code'],
                                   'value_semantics': {'known_invalid_values': ['err'],
                                                       'known_valid_or_legacy_values': ['200',
                                                                                        '100',
                                                                                        '001',
                                                                                        '002',
                                                                                        '111']}},
             'PYCSTALL.PYCSTCDE': {'business_description': 'Cost center code.',
                                   'extended_annotation': 'Cost center code. Only 4 distinct values in the whole '
                                                          'table (201, 202, 100, 00000), overwhelmingly 201 '
                                                          '(99.99%). Essentially a constant in this dataset — either '
                                                          'this company genuinely has almost all payroll cost '
                                                          'concentrated in one cost center, or cost-center '
                                                          "segmentation isn't meaningfully used here. '00000' (29 "
                                                          'rows) looks like a null-equivalent placeholder rather '
                                                          'than a real cost center.',
                                   'legacy_annotation': 'Cost center code. Only 4 distinct values in the whole table '
                                                        '(201, 202, 100, 00000), overwhelmingly 201 (99.99%). '
                                                        'Essentially a constant in this dataset — either this '
                                                        'company genuinely has almost all payroll cost concentrated '
                                                        "in one cost center, or cost-center segmentation isn't "
                                                        "meaningfully used here. '00000' (29 rows) looks like a "
                                                        'null-equivalent placeholder rather than a real cost '
                                                        'center.'},
             'PYCSTALL.PYDEPCDE': {'business_description': 'Department code.',
                                   'legacy_annotation': 'Department code. 99.9% identical to PYCSTCDE row-for-row in '
                                                        'this dataset — functionally a duplicate in practice, even '
                                                        'though conceptually "department" and "cost center" could '
                                                        'differ.'},
             'PYCSTALL.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code. 506 distinct employees.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYCSTALL.PYOSTAMP': {'business_description': 'Source module or process that posted this payroll '
                                                           'component row.',
                                   'extended_annotation': 'Source module/process identifier — not a human user ID in '
                                                          "this table, which is a different usage than we've seen "
                                                          'before. Values are PAYROL (98.8%, the standard monthly '
                                                          'payroll run), BNSDTL (0.9%, almost certainly "Bonus '
                                                          'Details" — a separate bonus-calculation process that also '
                                                          'posts rows here), LEVAPP (0.4%, "Leave Approval" — '
                                                          'leave-related payroll adjustments), and a single INTERN '
                                                          'row (likely an internship-payroll process).',
                                   'legacy_annotation': 'Source module or process that posted this payroll component '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'synonyms': ['posting source', 'source module'],
                                   'value_semantics': {'examples': ['PAYROL', 'BNSDTL', 'LEVAPP']}},
             'PYCSTALL.PYPAYMOD': {'business_description': 'Payment mode.',
                                   'extended_annotation': 'Payment mode. Constant \'B\' — almost certainly "Bank" '
                                                          '(paid via bank transfer), consistent with this being a '
                                                          "modern-ish software company's payroll rather than cash "
                                                          'disbursement. No other values observed in this export to '
                                                          "confirm what alternate codes (e.g. 'C' for Cash) would "
                                                          'look like.',
                                   'legacy_annotation': 'Payment mode. Constant \'B\' — almost certainly "Bank" '
                                                        '(paid via bank transfer), consistent with this being a '
                                                        "modern-ish software company's payroll rather than cash "
                                                        'disbursement. No other values observed in this export to '
                                                        "confirm what alternate codes (e.g. 'C' for Cash) would look "
                                                        'like.'},
             'PYCSTALL.PYPERCNT': {'business_description': 'Empty column.', 'legacy_annotation': 'Empty column.'},
             'PYCSTALL.PYPRFLAG': {'business_description': 'Processed flag.',
                                   'legacy_annotation': "Processed flag. Constant 'Y' — this table only contains "
                                                        "already-processed/finalized payroll cost rows; there's no "
                                                        'visibility here into pending/unprocessed records.'},
             'PYCSTALL.PYTRNCDE': {'business_description': 'Unused Column.', 'legacy_annotation': 'Unused Column.'},
             'PYCSTALL.PYTRNMON': {'business_description': 'Payroll-period month represented as a period-ending or '
                                                           'month-end date.',
                                   'extended_annotation': 'This is a payroll-period label, not necessarily the '
                                                          'calendar date on which a business event occurred.',
                                   'legacy_annotation': 'Payroll-period month represented as a period-ending or '
                                                        'month-end date. This is a payroll-period label, not '
                                                        'necessarily the calendar date on which a business event '
                                                        'occurred.',
                                   'semantic_role': 'date',
                                   'synonyms': ['payroll month', 'salary month', 'pay period'],
                                   'temporal_role': 'period'},
             'PYCSTALL.PYTSTAMP': {'business_description': 'Timestamp when the row was posted, paired with PYOSTAMP.',
                                   'legacy_annotation': 'Timestamp when the row was posted, paired with PYOSTAMP. '
                                                        'Standard audit column.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYCSTALL.PYTYPCDE': {'business_description': 'Payroll earning or deduction component represented by '
                                                           'the row.',
                                   'extended_annotation': 'Payroll component code — the real subject of each row. '
                                                          'Composite format matching PYCODMAS: ER (Earning, e.g. '
                                                          'ER016=one of the earning components, ER990/ER999 look '
                                                          'like summary/total rollup codes given their round, high '
                                                          'numbers and near-universal presence on every '
                                                          'employee-month) or DD (Deduction, e.g. DD009, DD014, '
                                                          'DD990 likely a deduction rollup/total similarly). '
                                                          "Cross-references PYCODMAS where PYHDRCDE='ER' or 'DD' and "
                                                          'PYSOFCDE=the numeric suffix. This is the column that '
                                                          'answers "what payroll component does this row '
                                                          'represent."  JOIN PATTERN — value is a concatenation of '
                                                          'two PYCODMAS columns. MUST join as: `JOIN PYCODMAS cm ON '
                                                          'cm.PYHDRCDE || cm.PYSOFCDE ` = <alias>.<COLUMN>`',
                                   'legacy_annotation': 'Payroll earning or deduction component represented by the '
                                                        'row.',
                                   'semantic_role': 'code',
                                   'synonyms': ['payroll component',
                                                'earning code',
                                                'deduction code',
                                                'salary component']},
             'PYCSTALL.PYWHOURS': {'business_description': 'Working-day count used as a payroll proration basis.',
                                   'extended_annotation': 'Despite the physical name ending in HOURS, the supplied '
                                                          'data represents days rather than hours.',
                                   'legacy_annotation': 'Working-day count used as a payroll proration basis. '
                                                        'Despite the physical name ending in HOURS, the supplied '
                                                        'data represents days rather than hours.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['working days', 'paid days', 'proration days'],
                                   'unit': 'days'},
             'PYDLYATN.PYAMOUNT': {'business_description': 'Daily monetary value for this attendance/leave day.',
                                   'legacy_annotation': 'Daily monetary value for this attendance/leave day.'},
             'PYDLYATN.PYATNCAT': {'business_description': 'Attendance category.',
                                   'legacy_annotation': 'Attendance category.'},
             'PYDLYATN.PYATNCCD': {'business_description': 'Cost center code.',
                                   'legacy_annotation': "Cost center code. Dominant value '201'."},
             'PYDLYATN.PYATNDTE': {'business_description': 'Attendance date.',
                                   'legacy_annotation': 'Attendance date. One row per employee per day (present or '
                                                        'on leave).'},
             'PYDLYATN.PYATNHRS': {'business_description': 'Working hours for the day.',
                                   'legacy_annotation': 'Working hours for the day.'},
             'PYDLYATN.PYATNTYP': {'business_description': 'Attendance/leave type code.',
                                   'extended_annotation': 'Attendance/leave type code. AT001 = regular working-day '
                                                          "attendance, cross-referencing table PYCODMAS's "
                                                          "PYHDRCDE='AT' category. The remaining rows are LV### "
                                                          'codes (LV013, LV001, LV006, LV015, LV014, LV012, LV007, '
                                                          "LV016, LV005, LV002 that match PYCODMAS's PYHDRCDE='LV' "
                                                          'leave-type codes exactly.  JOIN PATTERN — value is a '
                                                          'concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'Attendance/leave type code. AT001 = regular working-day '
                                                        "attendance, cross-referencing table PYCODMAS's "
                                                        "PYHDRCDE='AT' category. The remaining rows are LV### codes "
                                                        '(LV013, LV001, LV006, LV015, LV014, LV012, LV007, LV016, '
                                                        "LV005, LV002 that match PYCODMAS's PYHDRCDE='LV' leave-type "
                                                        'codes exactly.  JOIN PATTERN — value is a concatenation of '
                                                        'two PYCODMAS columns. MUST join as: `JOIN PYCODMAS cm ON '
                                                        'cm.PYHDRCDE || cm.PYSOFCDE ` = <alias>.<COLUMN>`'},
             'PYDLYATN.PYCOMCDE': {'business_description': 'Company code.',
                                   'legacy_annotation': "Company code. Constant '200' — same ERA InfoTech tenant as "
                                                        'every other table so far.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYDLYATN.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code. 472 distinct employees.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYDLYATN.PYOSTAMP': {'business_description': 'Source module/user identifier, same dual-purpose pattern '
                                                           'as PYCSTALL.PYOSTAMP.',
                                   'extended_annotation': 'Source module/user identifier, same dual-purpose pattern '
                                                          'as PYCSTALL.PYOSTAMP. Values here are mostly numeric '
                                                          'operator codes (000094, 000005, 000472, 000237 — 98.8% of '
                                                          "rows combined) with 'SYSTEM' making up the rest (9.0%) — "
                                                          "the reverse emphasis from PYCSTALL, where 'PAYROL'/module "
                                                          'names dominated. This looks more like real human/operator '
                                                          'IDs than module names in this table.',
                                   'legacy_annotation': 'Source module/user identifier, same dual-purpose pattern as '
                                                        'PYCSTALL.PYOSTAMP. Values here are mostly numeric operator '
                                                        'codes (000094, 000005, 000472, 000237 — 98.8% of rows '
                                                        "combined) with 'SYSTEM' making up the rest (9.0%) — the "
                                                        "reverse emphasis from PYCSTALL, where 'PAYROL'/module names "
                                                        'dominated. This looks more like real human/operator IDs '
                                                        'than module names in this table.',
                                   'semantic_role': 'audit'},
             'PYDLYATN.PYPRFLAG': {'business_description': 'Processed flag.',
                                   'legacy_annotation': "Processed flag. Mostly 'Y' when the transaction is "
                                                        "processed,  and  'N' when the transaction is not "
                                                        'processed.'},
             'PYDLYATN.PYSOURCE': {'business_description': 'Row origin/generation source.',
                                   'legacy_annotation': 'Row origin/generation source. Usually "generate" in most '
                                                        'rows.'},
             'PYDLYATN.PYTSTAMP': {'business_description': 'Timestamp when the row was posted.',
                                   'legacy_annotation': 'Timestamp when the row was posted. Standard audit column.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYEMPMAS.CONTREND': {'business_description': 'Contract end date.',
                                   'legacy_annotation': 'Contract end date.'},
             'PYEMPMAS.CONTRNUM': {'business_description': 'Contract Number.',
                                   'legacy_annotation': 'Contract Number.'},
             'PYEMPMAS.CONTRSTR': {'business_description': 'Contract start date.',
                                   'legacy_annotation': 'Contract start date.'},
             'PYEMPMAS.CONTRTYP': {'business_description': 'Contract Type.',
                                   'legacy_annotation': 'Contract Type. Usually null.'},
             'PYEMPMAS.FATHRNAM': {'business_description': "Employee's Father 's Name.",
                                   'legacy_annotation': "Employee's Father 's Name."},
             'PYEMPMAS.FIRSTNAM': {'business_description': 'First name of employee.',
                                   'legacy_annotation': 'First name of employee. Usually null. Given PYEMPNAM and '
                                                        'PYPPNAME both carry full names successfully, these are '
                                                        'abandoned schema columns'},
             'PYEMPMAS.FUN_DESIG_NAME': {'business_description': 'Computed/derived designation name.',
                                         'legacy_annotation': 'Computed/derived designation name.'},
             'PYEMPMAS.LASTNAME': {'business_description': 'Last name of employee.',
                                   'legacy_annotation': 'Last name of employee. Usually null. Given PYEMPNAM and '
                                                        'PYPPNAME both carry full names successfully, these are '
                                                        'abandoned schema columns'},
             'PYEMPMAS.MIDDLNAM': {'business_description': 'Middle name of employee.',
                                   'legacy_annotation': 'Middle name of employee. Usually null. Given PYEMPNAM and '
                                                        'PYPPNAME both carry full names successfully, these are '
                                                        'abandoned schema columns'},
             'PYEMPMAS.MOTHRNAM': {'business_description': "Employee mother's-name field.",
                                   'coverage_note': "Masked to the literal 'Test' for every employee; real mother's "
                                                    'name is not available.',
                                   'data_quality_flag': 'masked_constant',
                                   'legacy_annotation': "Employee mother's-name field.",
                                   'semantic_role': 'label',
                                   'synonyms': ['mother name']},
             'PYEMPMAS.NAIRPORT': {},
             'PYEMPMAS.NATATBIR': {},
             'PYEMPMAS.PONUMBER': {},
             'PYEMPMAS.PREVSERV': {},
             'PYEMPMAS.PYACCTNO': {'business_description': "Employee's Bank account number .",
                                   'legacy_annotation': "Employee's Bank account number ."},
             'PYEMPMAS.PYACMCDE': {'business_description': 'Employee Accommodation.',
                                   'legacy_annotation': 'Employee Accommodation. Refers to `PYCODMAS`.`PYHDRCDE` = '
                                                        'AC for explanation.'},
             'PYEMPMAS.PYACTYPE': {'business_description': 'Account type.',
                                   'legacy_annotation': 'Account type. Refer to `PYCODMAS.PYSOFCDE` = S05, or S01 '
                                                        'for explanation.'},
             'PYEMPMAS.PYATNFLG': {'business_description': "Attendance flag, all 'M'.",
                                   'legacy_annotation': "Attendance flag, all 'M'."},
             'PYEMPMAS.PYBASPAY': {'business_description': 'Base-pay field in the employee master.',
                                   'coverage_note': 'Masked to the constant 1 for every employee in this dataset; '
                                                    'not usable as real salary data.',
                                   'data_quality_flag': 'masked_constant',
                                   'legacy_annotation': 'Base-pay field in the employee master.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['base pay', 'basic salary'],
                                   'unit': 'BDT'},
             'PYEMPMAS.PYBLDGRP': {'business_description': "Employee's Blood Group.",
                                   'legacy_annotation': "Employee's Blood Group."},
             'PYEMPMAS.PYBNKLON': {'business_description': 'Bank loan flag.', 'legacy_annotation': 'Bank loan flag.'},
             'PYEMPMAS.PYCATCDE': {'business_description': 'Current employee category classification.',
                                   'legacy_annotation': 'Current employee category classification.',
                                   'semantic_role': 'code',
                                   'synonyms': ['employee category', 'staff category', 'employment category'],
                                   'value_semantics': {'code_domain': 'CT'}},
             'PYEMPMAS.PYCHLDRN': {'business_description': 'Number of children.',
                                   'legacy_annotation': 'Number of children.'},
             'PYEMPMAS.PYCNTCDE': {'business_description': 'Home district code, DK/RJ/BL/CG-prefixed — '
                                                           'cross-references PYCODMAS district categories.',
                                   'legacy_annotation': 'Home district code, DK/RJ/BL/CG-prefixed — cross-references '
                                                        'PYCODMAS district categories.  JOIN PATTERN — value is a '
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYEMPMAS.PYCOMBNK': {'business_description': "Company's bank code.",
                                   'legacy_annotation': "Company's bank code. BN-prefixed — cross-reference "
                                                        "PYCODMAS's BN (Bank) category.  JOIN PATTERN — value is a "
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYEMPMAS.PYCOMCDE': {'business_description': "Company code, constant '200' — same ERA InfoTech tenant.",
                                   'legacy_annotation': "Company code, constant '200' — same ERA InfoTech tenant.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYEMPMAS.PYCONFLG': {'business_description': 'Confirmed vs.',
                                   'legacy_annotation': "Confirmed vs. Probationary employment flag. 'C' stands for "
                                                        "permanent employee while 'P' stands for employee on their "
                                                        'probationary period.'},
             'PYEMPMAS.PYCURCDE': {'business_description': "Currency, constant 'BDT'.",
                                   'legacy_annotation': "Currency, constant 'BDT'."},
             'PYEMPMAS.PYDEPCDE': {'business_description': "Department/cost-center code, constant '201'.",
                                   'legacy_annotation': "Department/cost-center code, constant '201'."},
             'PYEMPMAS.PYDEPNDT': {'business_description': 'Number of dependents.',
                                   'legacy_annotation': 'Number of dependents.'},
             'PYEMPMAS.PYDESCDE': {'business_description': 'Current employee designation code.',
                                   'legacy_annotation': 'Current employee designation code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['designation', 'job title', 'employee designation', 'position'],
                                   'value_semantics': {'code_domain': 'DG'}},
             'PYEMPMAS.PYDIVCDE': {'business_description': 'Current organizational division code.',
                                   'extended_annotation': 'Division code, DV-prefixed composite — cross-references '
                                                          "PYCODMAS PYHDRCDE='DV', same pattern as "
                                                          'PYATNYER.PYDIVCDE. JOIN PATTERN — value is a '
                                                          'concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'Current organizational division code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['division', 'business division', 'organizational division'],
                                   'value_semantics': {'code_domain': 'DV'}},
             'PYEMPMAS.PYDIVCOD': {'business_description': 'Geographic Division name for Bangladesh, spelled out '
                                                           '(Dhaka/Rajshahi/Chittagong/etc.)',
                                   'legacy_annotation': 'Geographic Division name for Bangladesh, spelled out '
                                                        '(Dhaka/Rajshahi/Chittagong/etc.)'},
             'PYEMPMAS.PYDLYRTE': {},
             'PYEMPMAS.PYDSTCDE': {},
             'PYEMPMAS.PYEFFDTE': {'business_description': 'Effective date (for the current record/status).',
                                   'legacy_annotation': 'Effective date (for the current record/status). If any '
                                                        'employee has changed history, this column records the date '
                                                        'of last change.'},
             'PYEMPMAS.PYEIMAGE': {},
             'PYEMPMAS.PYEIMAGE2': {'business_description': 'Photo of the employee.',
                                    'legacy_annotation': 'Photo of the employee.'},
             'PYEMPMAS.PYEMPBNK': {'business_description': "Employee's bank code.",
                                   'legacy_annotation': "Employee's bank code. BN-prefixed — cross-reference "
                                                        "PYCODMAS's BN (Bank) category.  JOIN PATTERN — value is a "
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYEMPMAS.PYEMPBRH': {'business_description': 'Bank branch — 100% null.',
                                   'legacy_annotation': 'Bank branch — 100% null.'},
             'PYEMPMAS.PYEMPCDE': {'business_description': 'Unique employee code.',
                                   'legacy_annotation': 'Unique employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee ID', 'staff code', 'personnel number']},
             'PYEMPMAS.PYEMPDOB': {'business_description': 'Employee Date of birth.',
                                   'legacy_annotation': 'Employee Date of birth.'},
             'PYEMPMAS.PYEMPFLN': {},
             'PYEMPMAS.PYEMPNAM': {'business_description': "Employee's current full display name.",
                                   'legacy_annotation': "Employee's current full display name.",
                                   'semantic_role': 'label',
                                   'synonyms': ['employee name', 'staff name', 'full name']},
             'PYEMPMAS.PYEMPSEX': {'business_description': 'Employee Gender.',
                                   'legacy_annotation': "Employee Gender. Employee Sex. 2 distinct values: 'M' for "
                                                        "male, 'F' for female."},
             'PYEMPMAS.PYEMPTYP': {'business_description': 'Employee type, TY-prefixed (TY001=481, TY002=30) — '
                                                           "cross-references PYCODMAS PYHDRCDE='TY'.",
                                   'legacy_annotation': 'Employee type, TY-prefixed (TY001=481, TY002=30) — '
                                                        "cross-references PYCODMAS PYHDRCDE='TY'. JOIN PATTERN — "
                                                        'value is a concatenation of two PYCODMAS columns. MUST join '
                                                        'as: `JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYEMPMAS.PYESICNO': {'business_description': 'ESIC number.',
                                   'legacy_annotation': 'ESIC number. Null Column.'},
             'PYEMPMAS.PYFLYPSG': {},
             'PYEMPMAS.PYFRDMDT': {},
             'PYEMPMAS.PYFREDOM': {},
             'PYEMPMAS.PYGRDCDE': {'business_description': "Employee's current grade code.",
                                   'legacy_annotation': "Employee's current grade code.",
                                   'semantic_role': 'code',
                                   'synonyms': ['grade', 'employee grade', 'staff grade'],
                                   'value_semantics': {'code_domain': 'GR'}},
             'PYEMPMAS.PYGRTRUL': {'business_description': 'Gratuity Rule, related to some table.',
                                   'legacy_annotation': 'Gratuity Rule, related to some table. By default 1, all 1.'},
             'PYEMPMAS.PYGRWREF': {'business_description': 'Document number of change.',
                                   'legacy_annotation': 'Document number of change.'},
             'PYEMPMAS.PYHEIGHT': {'business_description': "Employee's Height.",
                                   'legacy_annotation': "Employee's Height."},
             'PYEMPMAS.PYHOBIES': {'business_description': 'Hobbies.',
                                   'legacy_annotation': 'Hobbies. Usually NULL and useless information.'},
             'PYEMPMAS.PYHRSRTE': {},
             'PYEMPMAS.PYIDNMRK': {'business_description': 'Identification Mark.',
                                   'legacy_annotation': 'Identification Mark. Unused column.'},
             'PYEMPMAS.PYJOCODE': {'business_description': 'Confirmation Date.',
                                   'legacy_annotation': 'Confirmation Date. After confirmation from probation '
                                                        'period.'},
             'PYEMPMAS.PYJOINDT': {'business_description': "Employee's joining or employment start date.",
                                   'legacy_annotation': "Employee's joining or employment start date.",
                                   'semantic_role': 'date',
                                   'synonyms': ['joining date', 'hire date', 'employment start date'],
                                   'temporal_role': 'event_date'},
             'PYEMPMAS.PYJONRNK': {'business_description': 'Joining Rank — 65 distinct values; likely the '
                                                           'seniority/hierarchy rank at time of joining, consistent '
                                                           "with PYAMOUNT's role in PYCODMAS's DG category.",
                                   'legacy_annotation': 'Joining Rank — 65 distinct values; likely the '
                                                        'seniority/hierarchy rank at time of joining, consistent '
                                                        "with PYAMOUNT's role in PYCODMAS's DG category."},
             'PYEMPMAS.PYKLKFLG': {},
             'PYEMPMAS.PYLEVRUL': {'business_description': 'Leave-rule identifier assigned to the employee; '
                                                           'determines eligible leave codes through PYLEVDEF.',
                                   'legacy_annotation': 'Leave-rule identifier assigned to the employee; determines '
                                                        'eligible leave codes through PYLEVDEF.',
                                   'semantic_role': 'code',
                                   'synonyms': ['leave rule', 'leave eligibility rule']},
             'PYEMPMAS.PYLIABFL': {},
             'PYEMPMAS.PYLOCCDE': {'business_description': 'Location Code.',
                                   'legacy_annotation': 'Location Code. Depends on branch. Comes from '
                                                        '`PYCODMAS`.`PYHDRCDE` = LC.'},
             'PYEMPMAS.PYMARTST': {'business_description': 'Marital-status field.',
                                   'coverage_note': "Masked to 'MSSIN' for every employee; real marital status is "
                                                    'not available in this dataset.',
                                   'data_quality_flag': 'masked_constant',
                                   'legacy_annotation': 'Marital-status field.',
                                   'semantic_role': 'code',
                                   'synonyms': ['marital status']},
             'PYEMPMAS.PYNAMBNG': {'business_description': 'Name in Bangla" (Bengali-script name).',
                                   'legacy_annotation': 'Name in Bangla" (Bengali-script name). Usually NULL.'},
             'PYEMPMAS.PYNATEXP': {'business_description': 'Employee nationality.',
                                   'legacy_annotation': "Employee nationality. By default 'NTBAN' for Bangladeshi."},
             'PYEMPMAS.PYNATIVE': {'business_description': 'Home district/native place in text (village/town).',
                                   'legacy_annotation': 'Home district/native place in text (village/town).'},
             'PYEMPMAS.PYOFERDT': {'business_description': 'Offer letter date.',
                                   'legacy_annotation': 'Offer letter date.'},
             'PYEMPMAS.PYOFERNO': {'business_description': 'Offer letter number.',
                                   'legacy_annotation': 'Offer letter number.'},
             'PYEMPMAS.PYOFMAIL': {'business_description': 'Office email.', 'legacy_annotation': 'Office email.'},
             'PYEMPMAS.PYOSTAMP': {'business_description': 'Last-updated-by operator code — 12 distinct values, all '
                                                           'look like real operator IDs (000476, 000472, 000094, '
                                                           'etc.), consistent with the audit-column pattern across '
                                                           'every table.',
                                   'legacy_annotation': 'Last-updated-by operator code — 12 distinct values, all '
                                                        'look like real operator IDs (000476, 000472, 000094, etc.), '
                                                        'consistent with the audit-column pattern across every '
                                                        'table.',
                                   'semantic_role': 'audit'},
             'PYEMPMAS.PYPASSNO': {'business_description': 'Passport number.',
                                   'legacy_annotation': 'Passport number.'},
             'PYEMPMAS.PYPAYMOD': {'business_description': 'Pay mode.',
                                   'legacy_annotation': "Pay mode. 'B' means bank."},
             'PYEMPMAS.PYPERCNT': {},
             'PYEMPMAS.PYPFNUMB': {'business_description': 'Provident Fund number.',
                                   'legacy_annotation': 'Provident Fund number. Null Column.'},
             'PYEMPMAS.PYPPNAME': {'business_description': 'Preferred Print Name.',
                                   'legacy_annotation': 'Preferred Print Name.'},
             'PYEMPMAS.PYPRCYCL': {'business_description': 'Pay cycle — 3 distinct values (1 for executive, 2 for '
                                                           'officer, 3 for support staff), payroll-run cadence '
                                                           'identifier.',
                                   'legacy_annotation': 'Pay cycle — 3 distinct values (1 for executive, 2 for '
                                                        'officer, 3 for support staff), payroll-run cadence '
                                                        'identifier.'},
             'PYEMPMAS.PYPRFLAG': {'business_description': 'Processed flag — 2 distinct values, same role as seen in '
                                                           'PYCSTALL/PYDLYATN.',
                                   'legacy_annotation': 'Processed flag — 2 distinct values, same role as seen in '
                                                        'PYCSTALL/PYDLYATN.'},
             'PYEMPMAS.PYPRINFG': {},
             'PYEMPMAS.PYPSGCDE': {},
             'PYEMPMAS.PYREFERN': {'business_description': 'Reference of this employee from CV.',
                                   'legacy_annotation': 'Reference of this employee from CV.'},
             'PYEMPMAS.PYREJOIN': {'business_description': 'Rejoin date in the company after leaving once.',
                                   'legacy_annotation': 'Rejoin date in the company after leaving once.'},
             'PYEMPMAS.PYREMARK': {},
             'PYEMPMAS.PYREVDTE': {'business_description': 'Review date.',
                                   'legacy_annotation': 'Review date. Unique per employee.'},
             'PYEMPMAS.PYRLGCDE': {'business_description': 'Employee Religion.',
                                   'legacy_annotation': 'Employee Religion. Religion codes — `RGISM` for muslim, '
                                                        '`RGHIN` for hindu, `RGBUD` for buddhist, `RGCRT`. JOIN '
                                                        'PATTERN — value is a concatenation of two PYCODMAS columns. '
                                                        'MUST join as: `JOIN PYCODMAS cm ON cm.PYHDRCDE || '
                                                        'cm.PYSOFCDE ` = <alias>.<COLUMN>`'},
             'PYEMPMAS.PYRULCDE': {'business_description': 'Rule code, unsure purpose.',
                                   'legacy_annotation': 'Rule code, unsure purpose.'},
             'PYEMPMAS.PYRUTCDE': {},
             'PYEMPMAS.PYSCQFLG': {},
             'PYEMPMAS.PYSCQTYP': {},
             'PYEMPMAS.PYSECCOD': {},
             'PYEMPMAS.PYSOCDTE': {},
             'PYEMPMAS.PYSOCSEC': {'business_description': 'National ID/social-security-equivalent number.',
                                   'legacy_annotation': 'National ID/social-security-equivalent number.'},
             'PYEMPMAS.PYSPSDOB': {'business_description': "Employee's Spouse's date of birth.",
                                   'legacy_annotation': "Employee's Spouse's date of birth."},
             'PYEMPMAS.PYSPSNAM': {'business_description': "Employee's Spouse's Name.",
                                   'legacy_annotation': "Employee's Spouse's Name."},
             'PYEMPMAS.PYSTATUS': {'business_description': 'Employee status code, ST-prefixed — cross-references '
                                                           "PYCODMAS PYHDRCDE='ST'.",
                                   'legacy_annotation': 'Employee status code, ST-prefixed — cross-references '
                                                        "PYCODMAS PYHDRCDE='ST'. JOIN PATTERN — value is a "
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYEMPMAS.PYSTDATE': {'business_description': 'Date the current status took effect.',
                                   'legacy_annotation': 'Date the current status took effect.'},
             'PYEMPMAS.PYSUPPLT': {'business_description': 'Supplement/allowance amount.',
                                   'legacy_annotation': 'Supplement/allowance amount. Usually NULL value.'},
             'PYEMPMAS.PYTECHFG': {},
             'PYEMPMAS.PYTICKET': {},
             'PYEMPMAS.PYTINNUM': {},
             'PYEMPMAS.PYTKTCDE': {},
             'PYEMPMAS.PYTOTPSG': {},
             'PYEMPMAS.PYTSTAMP': {'business_description': 'Last-updated-at timestamp.',
                                   'legacy_annotation': 'Last-updated-at timestamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYEMPMAS.PYUSFLG1': {'business_description': 'Generic user flag',
                                   'legacy_annotation': 'Generic user flag'},
             'PYEMPMAS.PYUSFLG2': {'business_description': 'Generic user flag',
                                   'legacy_annotation': 'Generic user flag'},
             'PYEMPMAS.PYUSFLG3': {'business_description': 'Generic user flag',
                                   'legacy_annotation': 'Generic user flag'},
             'PYEMPMAS.PYUSFLG4': {'business_description': 'Generic user flag',
                                   'legacy_annotation': 'Generic user flag'},
             'PYEMPMAS.PYUSFLG5': {'business_description': 'Generic user flag',
                                   'legacy_annotation': 'Generic user flag'},
             'PYEMPMAS.PYVISSTS': {},
             'PYEMPMAS.PYVOTRID': {'business_description': 'Voter ID.', 'legacy_annotation': 'Voter ID.'},
             'PYEMPMAS.PYWEIGHT': {'business_description': "Employee's Weight.",
                                   'legacy_annotation': "Employee's Weight."},
             'PYEMPMAS.PYYTDSCH': {},
             'PYEMPMAS.REMARKS1': {},
             'PYEMPMAS.REMARKS2': {},
             'PYEMPMAS.REPLFLAG': {},
             'PYERINCL.LOSPAYFL': {},
             'PYERINCL.PYCATCDE': {},
             'PYERINCL.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYERINCL.PYERNCDE': {},
             'PYERINCL.PYHDRCDE': {},
             'PYERINCL.PYOSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYERINCL.PYPERCEN': {},
             'PYERINCL.PYPERCN1': {},
             'PYERINCL.PYSOFCDE': {},
             'PYERINCL.PYTSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYERRLOG.PYCATCDE': {'business_description': 'Employee category (CT001/CT002/CT003) — cross-references '
                                                           "PYCODMAS PYHDRCDE='CT'.",
                                   'legacy_annotation': 'Employee category (CT001/CT002/CT003) — cross-references '
                                                        "PYCODMAS PYHDRCDE='CT'. Perfectly correlated with PYPRCYCL "
                                                        '(see below).'},
             'PYERRLOG.PYCOMCDE': {'business_description': "Company code, constant '200' - ERA Infotech Limited.",
                                   'legacy_annotation': "Company code, constant '200' - ERA Infotech Limited.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYERRLOG.PYCSTCDE': {'business_description': "Cost center code, constant '201' — same convention as "
                                                           'every other payroll table.',
                                   'legacy_annotation': "Cost center code, constant '201' — same convention as every "
                                                        'other payroll table.'},
             'PYERRLOG.PYEMPCDE': {'business_description': 'Employee code — the employee whose payroll processing '
                                                           'hit the error.',
                                   'legacy_annotation': 'Employee code — the employee whose payroll processing hit '
                                                        'the error.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYERRLOG.PYERDDCD': {'business_description': 'NULL column.',
                                   'legacy_annotation': 'NULL column. Name suggests "Error/Deduction Code" — '
                                                        'possibly reserved for a more structured '
                                                        'error-classification scheme that was never populated in '
                                                        'favor of the free-text PYREMAR'},
             'PYERRLOG.PYOBJNAM': {'business_description': 'The database object the failing code was trying to '
                                                           'access — PYDLYATN (97%) or PYMTHEND (3%).',
                                   'legacy_annotation': 'The database object the failing code was trying to access — '
                                                        'PYDLYATN (97%) or PYMTHEND (3%). This is the direct pointer '
                                                        "to which table's data was missing."},
             'PYERRLOG.PYOBJTYP': {'business_description': "Type of the object in PYOBJNAM — constant 'Table' in "
                                                           'this export (no procedure/view failures captured here, '
                                                           'only able-read failures).',
                                   'legacy_annotation': "Type of the object in PYOBJNAM — constant 'Table' in this "
                                                        'export (no procedure/view failures captured here, only '
                                                        'able-read failures).'},
             'PYERRLOG.PYOSTAMP': {'business_description': 'Operator/process identifier that generated the log row — '
                                                           'mostly numeric batch-job IDs (000094, 000005, 000472) '
                                                           "plus 'SYSTEM', and one human-looking value (MRUMAN, 1 "
                                                           'row) suggesting a manual investigation/re-run rather '
                                                           'than an automated...',
                                   'legacy_annotation': 'Operator/process identifier that generated the log row — '
                                                        'mostly numeric batch-job IDs (000094, 000005, 000472) plus '
                                                        "'SYSTEM', and one human-looking value (MRUMAN, 1 row) "
                                                        'suggesting a manual investigation/re-run rather than an '
                                                        'automated batch.',
                                   'semantic_role': 'audit'},
             'PYERRLOG.PYPRCMTH': {'business_description': 'Payroll processing month (1–12) — the month of the batch '
                                                           'run that failed, not necessarily the same as the '
                                                           'attendance month being fetched.',
                                   'legacy_annotation': 'Payroll processing month (1–12) — the month of the batch '
                                                        'run that failed, not necessarily the same as the attendance '
                                                        'month being fetched.'},
             'PYERRLOG.PYPRCYCL': {'business_description': 'Payroll batch/cycle number — confirmed to be a direct '
                                                           'proxy for employee category (1=CT001, 2=CT002, 3=CT003), '
                                                           'payroll runs per employee category.',
                                   'legacy_annotation': 'Payroll batch/cycle number — confirmed to be a direct proxy '
                                                        'for employee category (1=CT001, 2=CT002, 3=CT003), payroll '
                                                        'runs per employee category. This company runs payroll in '
                                                        'separate batches per employee category rather than as one '
                                                        'company-wide run.'},
             'PYERRLOG.PYPRCYER': {'business_description': 'Payroll processing year.',
                                   'legacy_annotation': 'Payroll processing year. Range 2009–2025, with a heavy '
                                                        'concentration in 2018.'},
             'PYERRLOG.PYPRFLAG': {'business_description': 'Processed flag.',
                                   'legacy_annotation': "Processed flag. Takes values 'Y' and 'N'."},
             'PYERRLOG.PYREFERN': {'business_description': 'Source process/module name that logged the error — '
                                                           "'PAYROL' (97%, the standard monthly payroll batch) or "
                                                           "'Month End' (3%, the month-end closing process).",
                                   'extended_annotation': 'Source process/module name that logged the error — '
                                                          "'PAYROL' (97%, the standard monthly payroll batch) or "
                                                          "'Month End' (3%, the month-end closing process). Same "
                                                          'dual-purpose "module identifier" role as PYOSTAMP played '
                                                          'in PYCSTALL, just under a different column name here.',
                                   'legacy_annotation': "Source process/module name that logged the error — 'PAYROL' "
                                                        "(97%, the standard monthly payroll batch) or 'Month End' "
                                                        '(3%, the month-end closing process). Same dual-purpose '
                                                        '"module identifier" role as PYOSTAMP played in PYCSTALL, '
                                                        'just under a different column name here.'},
             'PYERRLOG.PYREMARK': {'business_description': 'The actual human-readable error message — this is the '
                                                           'column doing the real work.',
                                   'legacy_annotation': 'The actual human-readable error message — this is the '
                                                        'column doing the real work.'},
             'PYERRLOG.PYSOURCE': {'business_description': 'Name of the failing procedure/form — '
                                                           'Dpr_Fetching_Attendance for the dominant pattern (97%), '
                                                           'null for the Month End form-based errors.',
                                   'extended_annotation': 'Name of the failing procedure/form — '
                                                          'Dpr_Fetching_Attendance for the dominant pattern (97%), '
                                                          'null for the Month End form-based errors. Despite the '
                                                          'generous 1000-byte width (presumably meant to hold full '
                                                          "SQL text or stack traces), in practice it's only ever "
                                                          'used for a short procedure name.',
                                   'legacy_annotation': 'Name of the failing procedure/form — '
                                                        'Dpr_Fetching_Attendance for the dominant pattern (97%), '
                                                        'null for the Month End form-based errors. Despite the '
                                                        'generous 1000-byte width (presumably meant to hold full SQL '
                                                        "text or stack traces), in practice it's only ever used for "
                                                        'a short procedure name.'},
             'PYERRLOG.PYSQLCDE': {'business_description': 'designed to hold a raw Oracle SQL error code (e.g.',
                                   'extended_annotation': 'designed to hold a raw Oracle SQL error code (e.g. '
                                                          'ORA-01403) for genuine unhandled database exceptions, but '
                                                          'every error in this dataset is a custom, '
                                                          'deliberately-raised application-level error instead '
                                                          '(business logic catching "no data" and logging a friendly '
                                                          'message) — so this column has simply never been exercised '
                                                          'in the data we have. 100 % NULL unused column.',
                                   'legacy_annotation': 'designed to hold a raw Oracle SQL error code (e.g. '
                                                        'ORA-01403) for genuine unhandled database exceptions, but '
                                                        'every error in this dataset is a custom, '
                                                        'deliberately-raised application-level error instead '
                                                        '(business logic catching "no data" and logging a friendly '
                                                        'message) — so this column has simply never been exercised '
                                                        'in the data we have. 100 % NULL unused column.'},
             'PYERRLOG.PYSQLERR': {'business_description': "Reserved for raw Oracle error text that hasn't occurred "
                                                           'in this dataset.',
                                   'legacy_annotation': "Reserved for raw Oracle error text that hasn't occurred in "
                                                        'this dataset. 100% NULL unused column.'},
             'PYERRLOG.PYSRCTYP': {'business_description': "Type of the failing source — 'Procedure' (97%) or 'Form' "
                                                           '(3%), matching PYSOURCE/PYOBJNAM split exactly.',
                                   'legacy_annotation': "Type of the failing source — 'Procedure' (97%) or 'Form' "
                                                        '(3%), matching PYSOURCE/PYOBJNAM split exactly.'},
             'PYERRLOG.PYTSTAMP': {'business_description': 'Timestamp the error was logged.',
                                   'legacy_annotation': 'Timestamp the error was logged.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYEXTCUR.ACTVCODE': {'business_description': 'Activity/language code — EX### (hobby/extra-curricular) '
                                                           'or LG### (language), composite-referencing PYCODMAS.',
                                   'legacy_annotation': 'Activity/language code — EX### (hobby/extra-curricular) or '
                                                        'LG### (language), composite-referencing PYCODMAS.'},
             'PYEXTCUR.ACTVDESC': {'business_description': 'Free-text description of the activity (for EX rows) or '
                                                           'the language name (for LG rows, e.g.',
                                   'legacy_annotation': 'Free-text description of the activity (for EX rows) or the '
                                                        'language name (for LG rows, e.g. "ENGLISH", "BENGALI", '
                                                        '"ARABIC", "MANDARIN"). Quality varies widely — see data '
                                                        'quality note above.'},
             'PYEXTCUR.COMPCODE': {'business_description': "Company code, constant '200' - ERA Infotech Limited.",
                                   'legacy_annotation': "Company code, constant '200' - ERA Infotech Limited.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYEXTCUR.EMPLCODE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYEXTCUR.LISTNFLG': {'business_description': 'Proficiency level per skill (Listening) — only populated '
                                                           'for LG (language) rows.',
                                   'legacy_annotation': 'Proficiency level per skill (Listening) — only populated '
                                                        'for LG (language) rows. Exact meaning of G/E/B codes not '
                                                        'confirmed; likely Good/Excellent/Basic on a simple scale.'},
             'PYEXTCUR.OPRSTAMP': {'business_description': 'Operator Stamp employee ID.',
                                   'legacy_annotation': 'Operator Stamp employee ID. Standard audit pair (note: also '
                                                        'uses the non-standard naming convention, matching '
                                                        'EMPLCODE/COMPCODE).',
                                   'semantic_role': 'audit'},
             'PYEXTCUR.READFLAG': {'business_description': 'Proficiency level per skill (Reading) — only populated '
                                                           'for LG (language) rows.',
                                   'legacy_annotation': 'Proficiency level per skill (Reading) — only populated for '
                                                        'LG (language) rows. Exact meaning of G/E/B codes not '
                                                        'confirmed; likely Good/Excellent/Basic on a simple scale.'},
             'PYEXTCUR.SPEAKFLG': {'business_description': 'Proficiency level per skill (Speaking) — only populated '
                                                           'for LG (language) rows.',
                                   'legacy_annotation': 'Proficiency level per skill (Speaking) — only populated for '
                                                        'LG (language) rows. Exact meaning of G/E/B codes not '
                                                        'confirmed; likely Good/Excellent/Basic on a simple scale.'},
             'PYEXTCUR.TIMSTAMP': {'business_description': 'Timestamp of the modification.',
                                   'legacy_annotation': 'Timestamp of the modification. Standard audit pair (note: '
                                                        'also uses the non-standard naming convention, matching '
                                                        'EMPLCODE/COMPCODE).',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYEXTCUR.WRITEFLG': {'business_description': 'Proficiency level per skill (Writing) — only populated '
                                                           'for LG (language) rows.',
                                   'legacy_annotation': 'Proficiency level per skill (Writing) — only populated for '
                                                        'LG (language) rows. Exact meaning of G/E/B codes not '
                                                        'confirmed; likely Good/Excellent/Basic on a simple scale.'},
             'PYFNDPRF.EANMONTH': {'business_description': "Constant '00' — whole-year summary sentinel, not a real "
                                                           'month.',
                                   'legacy_annotation': "Constant '00' — whole-year summary sentinel, not a real "
                                                        'month.'},
             'PYFNDPRF.EARNCODE': {'business_description': 'DD014 (Employee PF contribution, likely) or ER016 '
                                                           '(Employer PF contribution, likely) — '
                                                           'composite-referencing PYCODMAS.',
                                   'extended_annotation': 'DD014 (Employee PF contribution, likely) or ER016 '
                                                          '(Employer PF contribution, likely) — '
                                                          'composite-referencing PYCODMAS.  JOIN PATTERN — value is '
                                                          'a concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE  = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'DD014 (Employee PF contribution, likely) or ER016 (Employer '
                                                        'PF contribution, likely) — composite-referencing PYCODMAS.  '
                                                        'JOIN PATTERN — value is a concatenation of two PYCODMAS '
                                                        'columns. MUST join as: `JOIN PYCODMAS cm ON cm.PYHDRCDE || '
                                                        'cm.PYSOFCDE  = <alias>.<COLUMN>`'},
             'PYFNDPRF.EARNYEAR': {'business_description': 'Fund-year start.',
                                   'legacy_annotation': 'Fund-year start.'},
             'PYFNDPRF.EARNYRTO': {'business_description': 'Fund-year end.', 'legacy_annotation': 'Fund-year end.'},
             'PYFNDPRF.OPRSTAMP': {'business_description': "Constant 'SYSTEM' — this is a fully batch-generated "
                                                           'summary table, no manual entries.',
                                   'legacy_annotation': "Constant 'SYSTEM' — this is a fully batch-generated summary "
                                                        'table, no manual entries.',
                                   'semantic_role': 'audit'},
             'PYFNDPRF.PYCOMCDE': {'business_description': "Company code — '200' (424 rows) and '100' (88 rows, all "
                                                           'from the earlier 2005–2008 fund years).',
                                   'legacy_annotation': "Company code — '200' (424 rows) and '100' (88 rows, all "
                                                        'from the earlier 2005–2008 fund years). Same legacy '
                                                        'company-code pattern seen in PYCSTALL.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYFNDPRF.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYFNDPRF.RCSTATUS': {'business_description': 'Record status, constant \'F\' — likely "Finalized."',
                                   'legacy_annotation': 'Record status, constant \'F\' — likely "Finalized."'},
             'PYFNDPRF.TIMSTAMP': {'business_description': 'Standard audit timestamp.',
                                   'legacy_annotation': 'Standard audit timestamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYFNDPRF.TOTDDAMT': {'business_description': 'Total deduction amount.',
                                   'legacy_annotation': 'Total deduction amount.'},
             'PYFNDPRF.TOTERAMT': {'business_description': 'Total earning amount for the fund year.',
                                   'legacy_annotation': 'Total earning amount for the fund year.'},
             'PYFNDPRF.TOTPFAMT': {'business_description': 'Total PF amount.',
                                   'legacy_annotation': 'Total PF amount.'},
             'PYFXTRNS.PYAMOUNT': {'business_description': 'Payroll amount.', 'legacy_annotation': 'Payroll amount.'},
             'PYFXTRNS.PYCOMCDE': {'business_description': "Company code — mostly '200','100', plus a handful of "
                                                           "corrupted values 'XXX', 'K19'.",
                                   'legacy_annotation': "Company code — mostly '200','100', plus a handful of "
                                                        "corrupted values 'XXX', 'K19'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYFXTRNS.PYDELETE': {'business_description': 'Soft-delete flag — 100% null in this export; no '
                                                           'soft-deleted rows present currently.',
                                   'legacy_annotation': 'Soft-delete flag — 100% null in this export; no '
                                                        'soft-deleted rows present currently.'},
             'PYFXTRNS.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYFXTRNS.PYERDDCD': {'business_description': 'Earning/Deduction component code, composite ER###/DD### '
                                                           'format → PYCODMAS.',
                                   'extended_annotation': 'Earning/Deduction component code, composite ER###/DD### '
                                                          'format → PYCODMAS. Part of the primary key — one row per '
                                                          'employee per component.  JOIN PATTERN — value is a '
                                                          'concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'Earning/Deduction component code, composite ER###/DD### '
                                                        'format → PYCODMAS. Part of the primary key — one row per '
                                                        'employee per component.  JOIN PATTERN — value is a '
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYFXTRNS.PYOSTAMP': {'business_description': 'Operator/source stamp — mix of real operator codes and '
                                                           'what look like bulk-import identifiers (EXLLOD, EXCEL, '
                                                           'EXCELU).',
                                   'legacy_annotation': 'Operator/source stamp — mix of real operator codes and what '
                                                        'look like bulk-import identifiers (EXLLOD, EXCEL, EXCELU).',
                                   'semantic_role': 'audit'},
             'PYFXTRNS.PYPRFLAG': {'business_description': "Only ever 'N' or null — never 'Y' in this data, unlike "
                                                           'every other table.',
                                   'legacy_annotation': "Only ever 'N' or null — never 'Y' in this data, unlike "
                                                        'every other table. Consistent with this being a '
                                                        'standing-assignment template table rather than a '
                                                        'processed-transaction log — "processed" may simply not '
                                                        "apply to this table's rows."},
             'PYFXTRNS.PYRTDNON': {'business_description': 'Recurring/standing flag (Y=applies every cycle, '
                                                           "N=doesn't), DEFAULT 'Y' per the DDL.",
                                   'legacy_annotation': "Recurring/standing flag (Y=applies every cycle, N=doesn't), "
                                                        "DEFAULT 'Y' per the DDL."},
             'PYFXTRNS.PYTRNSER': {'business_description': '"Transaction Serial" — 100% null, unused in this data.',
                                   'legacy_annotation': '"Transaction Serial" — 100% null, unused in this data.'},
             'PYFXTRNS.PYTSTAMP': {'business_description': 'Standard audit timestamp.',
                                   'legacy_annotation': 'Standard audit timestamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYGRWDTL.PYARRAMT': {'business_description': 'Arrears amount generated by this component change.',
                                   'legacy_annotation': 'Arrears amount generated by this component change.'},
             'PYGRWDTL.PYCOMCDE': {'business_description': "Company code — '200', with minor anomalies: '100' "
                                                           "(legacy), and small corrupted-looking sets '500' , '201' "
                                                           ", and '1'.",
                                   'legacy_annotation': "Company code — '200', with minor anomalies: '100' (legacy), "
                                                        "and small corrupted-looking sets '500' , '201' , and '1'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYGRWDTL.PYDOCDTE': {'business_description': 'Date the document was raised.',
                                   'legacy_annotation': 'Date the document was raised.'},
             'PYGRWDTL.PYDOCNUM': {'business_description': 'Document number — the specific HR-action document '
                                                           'reference.',
                                   'legacy_annotation': 'Document number — the specific HR-action document '
                                                        'reference. Part of the primary key alongside doc '
                                                        'type/subtype/dates.'},
             'PYGRWDTL.PYDOCTYP': {'business_description': 'HR event/document type code '
                                                           '(IN/PR/JN/TF/RS/CF/NP/RO/RJ/TR/DE).',
                                   'extended_annotation': 'HR event/document type code '
                                                          '(IN/PR/JN/TF/RS/CF/NP/RO/RJ/TR/DE). IN (Increment, 1,014 '
                                                          'rows, most common), PR (Promotion, 574), JN (Joining, '
                                                          '528), TF (Transfer, 490), RS (Resignation, 357), CF '
                                                          '(Confirmation, 278 — matches the trigger condition '
                                                          'exactly), NP (unclear, 190), RO (unclear, 155), RJ '
                                                          '(Rejoin, 6), TR (Termination?, 4), DE (unclear, 2).',
                                   'legacy_annotation': 'HR event/document type code '
                                                        '(IN/PR/JN/TF/RS/CF/NP/RO/RJ/TR/DE). IN (Increment, 1,014 '
                                                        'rows, most common), PR (Promotion, 574), JN (Joining, 528), '
                                                        'TF (Transfer, 490), RS (Resignation, 357), CF '
                                                        '(Confirmation, 278 — matches the trigger condition '
                                                        'exactly), NP (unclear, 190), RO (unclear, 155), RJ (Rejoin, '
                                                        '6), TR (Termination?, 4), DE (unclear, 2).'},
             'PYGRWDTL.PYEFFDTE': {'business_description': 'Date the change takes/took effect — this is the date the '
                                                           'DPT_UPDATE_PYEMPMAS trigger compares against sysdate '
                                                           'before applying the update, so future-dated changes '
                                                           "won't propagate until their effective date passes.",
                                   'legacy_annotation': 'Date the change takes/took effect — this is the date the '
                                                        'DPT_UPDATE_PYEMPMAS trigger compares against sysdate before '
                                                        "applying the update, so future-dated changes won't "
                                                        'propagate until their effective date passes.'},
             'PYGRWDTL.PYEMPCDE': {'business_description': 'Employee code → PYEMPMAS.',
                                   'legacy_annotation': 'Employee code → PYEMPMAS.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYGRWDTL.PYERDDCD': {'business_description': 'The specific earning/deduction component that changed — '
                                                           'ER-prefixed or DD-prefixed, composite → PYCODMAS.',
                                   'legacy_annotation': 'The specific earning/deduction component that changed — '
                                                        'ER-prefixed or DD-prefixed, composite → PYCODMAS. Two '
                                                        "single-row anomalies don't follow the format — negligible, "
                                                        'flag as noise.'},
             'PYGRWDTL.PYNEWAMT': {'business_description': 'New amount for this component.',
                                   'legacy_annotation': 'New amount for this component.'},
             'PYGRWDTL.PYOLDAMT': {'business_description': 'Old amount for this component',
                                   'legacy_annotation': 'Old amount for this component'},
             'PYGRWDTL.PYOSTAMP': {'business_description': 'Operator stamp.',
                                   'legacy_annotation': 'Operator stamp. Includes SYSTEM, numeric codes, and one '
                                                        'human-named value (MRUMAN), consistent with patterns seen '
                                                        'elsewhere.',
                                   'semantic_role': 'audit'},
             'PYGRWDTL.PYPRFLAG': {'business_description': 'Processed flag — Y or null — rows either have been '
                                                           "processed or haven't been touched yet, no explicit "
                                                           '"processed but rejected" state visible.',
                                   'legacy_annotation': 'Processed flag — Y or null — rows either have been '
                                                        "processed or haven't been touched yet, no explicit "
                                                        '"processed but rejected" state visible.'},
             'PYGRWDTL.PYRTDNON': {'business_description': "Recurring/standing flag, DEFAULT 'Y' — same role as in "
                                                           'PYFXTRNS/PYEMPMAS: Y = this component change is a '
                                                           'standing/recurring one, N = a one-off adjustment.',
                                   'legacy_annotation': "Recurring/standing flag, DEFAULT 'Y' — same role as in "
                                                        'PYFXTRNS/PYEMPMAS: Y = this component change is a '
                                                        'standing/recurring one, N = a one-off adjustment.'},
             'PYGRWDTL.PYSUBTYP': {'business_description': '1 = effective/applied record (propagates to '
                                                           'PYEMPMAS/PYLFADUE via trigger); 2 = draft/reversed/not '
                                                           'applied.',
                                   'legacy_annotation': '1 = effective/applied record (propagates to '
                                                        'PYEMPMAS/PYLFADUE via trigger); 2 = draft/reversed/not '
                                                        'applied.'},
             'PYGRWDTL.PYTSTAMP': {'business_description': 'Timestamp record was updated.',
                                   'legacy_annotation': 'Timestamp record was updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYGRWHDR.NEW_FUN_DESIG_NAME': {'business_description': 'Computed functional designation after the HR '
                                                                     'change.',
                                             'legacy_annotation': 'Computed functional designation after the HR '
                                                                  'change.',
                                             'semantic_role': 'label',
                                             'synonyms': ['new functional designation']},
             'PYGRWHDR.OLD_FUN_DESIG_NAME': {'business_description': 'Computed functional designation before the HR '
                                                                     'change.',
                                             'legacy_annotation': 'Computed functional designation before the HR '
                                                                  'change.',
                                             'semantic_role': 'label',
                                             'synonyms': ['old functional designation']},
             'PYGRWHDR.PROCESED': {'business_description': 'A second processing-status flag (note the missing "S" in '
                                                           'the column name — likely a typo baked into the schema) — '
                                                           'distinct cardinality from PYPRFLAG, unclear exact '
                                                           'relationship between the two.',
                                   'legacy_annotation': 'A second processing-status flag (note the missing "S" in '
                                                        'the column name — likely a typo baked into the schema) — '
                                                        'distinct cardinality from PYPRFLAG, unclear exact '
                                                        'relationship between the two.'},
             'PYGRWHDR.PYARRAMT': {'business_description': 'Arrears amount.', 'legacy_annotation': 'Arrears amount.'},
             'PYGRWHDR.PYARRDTE': {},
             'PYGRWHDR.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. Default '200' for ERA Infotech Limited.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYGRWHDR.PYCONFLG': {'business_description': 'Confirmed/Probation flag (C/P) — this is the actual '
                                                           'source of PYEMPMAS.PYCONFLG, populated here first.',
                                   'legacy_annotation': 'Confirmed/Probation flag (C/P) — this is the actual source '
                                                        'of PYEMPMAS.PYCONFLG, populated here first.'},
             'PYGRWHDR.PYDGSDTE': {},
             'PYGRWHDR.PYDOCDTE': {'business_description': 'Date the document was raised.',
                                   'legacy_annotation': 'Date the document was raised.'},
             'PYGRWHDR.PYDOCNUM': {'business_description': 'Document number — the specific HR-action document '
                                                           'reference.',
                                   'legacy_annotation': 'Document number — the specific HR-action document '
                                                        'reference. Part of the primary key alongside doc '
                                                        'type/subtype/dates.'},
             'PYGRWHDR.PYDOCTYP': {'business_description': 'HR action or personnel-change document type.',
                                   'extended_annotation': 'HR event/document type code '
                                                          '(IN/PR/JN/TF/RS/CF/NP/RO/RJ/TR/DE). IN (Increment, 1,014 '
                                                          'rows, most common), PR (Promotion, 574), JN (Joining, '
                                                          '528), TF (Transfer, 490), RS (Resignation, 357), CF '
                                                          '(Confirmation, 278 — matches the trigger condition '
                                                          'exactly), NP (unclear, 190), RO (unclear, 155), RJ '
                                                          '(Rejoin, 6), TR (Termination?, 4), DE (unclear, 2).',
                                   'legacy_annotation': 'HR action or personnel-change document type.',
                                   'semantic_role': 'code',
                                   'synonyms': ['HR event type', 'personnel action type', 'change type'],
                                   'value_semantics': {'CF': 'Confirmation',
                                                       'IN': 'Increment',
                                                       'JN': 'Joining',
                                                       'PR': 'Promotion',
                                                       'RS': 'Resignation',
                                                       'TF': 'Transfer'}},
             'PYGRWHDR.PYDUEDTE': {},
             'PYGRWHDR.PYEFFDTE': {'business_description': 'Date on which the HR change becomes effective.',
                                   'legacy_annotation': 'Date on which the HR change becomes effective.',
                                   'semantic_role': 'date',
                                   'synonyms': ['effective date'],
                                   'temporal_role': 'effective_from'},
             'PYGRWHDR.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYGRWHDR.PYINDUDT': {},
             'PYGRWHDR.PYNEWACM': {'business_description': 'Accommodation code value after the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Accommodation code value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new accommodation code']},
             'PYGRWHDR.PYNEWACN': {'business_description': 'Bank or account number value after the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Bank or account number value after the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new bank or account number']},
             'PYGRWHDR.PYNEWALR': {},
             'PYGRWHDR.PYNEWATN': {'business_description': 'Attendance rule or setting value after the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Attendance rule or setting value after the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new attendance rule or setting']},
             'PYGRWHDR.PYNEWBAS': {'business_description': 'Base pay value after the HR change takes effect.',
                                   'legacy_annotation': 'Base pay value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new base pay']},
             'PYGRWHDR.PYNEWCAT': {'business_description': 'Employee category value after the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Employee category value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new employee category']},
             'PYGRWHDR.PYNEWCBK': {'business_description': 'Company bank value after the HR change takes effect.',
                                   'legacy_annotation': 'Company bank value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new company bank']},
             'PYGRWHDR.PYNEWCHL': {'business_description': 'Children count or value value after the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Children count or value value after the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new children count or value']},
             'PYGRWHDR.PYNEWCUR': {'business_description': 'Currency value after the HR change takes effect.',
                                   'legacy_annotation': 'Currency value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new currency']},
             'PYGRWHDR.PYNEWCYC': {'business_description': 'Payroll or employee cycle value after the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Payroll or employee cycle value after the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new payroll or employee cycle']},
             'PYGRWHDR.PYNEWDEP': {'business_description': 'Department value after the HR change takes effect.',
                                   'legacy_annotation': 'Department value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new department']},
             'PYGRWHDR.PYNEWDES': {'business_description': 'Designation value after the HR change takes effect.',
                                   'legacy_annotation': 'Designation value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new designation']},
             'PYGRWHDR.PYNEWDIV': {'business_description': 'Division value after the HR change takes effect.',
                                   'legacy_annotation': 'Division value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new division']},
             'PYGRWHDR.PYNEWDPN': {'business_description': 'Dependent count or value value after the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Dependent count or value value after the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new dependent count or value']},
             'PYGRWHDR.PYNEWEBK': {'business_description': 'Employee bank value after the HR change takes effect.',
                                   'legacy_annotation': 'Employee bank value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new employee bank']},
             'PYGRWHDR.PYNEWETY': {},
             'PYGRWHDR.PYNEWFPS': {},
             'PYGRWHDR.PYNEWGRD': {'business_description': 'Grade value after the HR change takes effect.',
                                   'legacy_annotation': 'Grade value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new grade']},
             'PYGRWHDR.PYNEWGTR': {'business_description': 'Gratuity rule value after the HR change takes effect.',
                                   'legacy_annotation': 'Gratuity rule value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new gratuity rule']},
             'PYGRWHDR.PYNEWLOC': {'business_description': 'Location code value after the HR change takes effect.',
                                   'legacy_annotation': 'Location code value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new location code']},
             'PYGRWHDR.PYNEWLVR': {'business_description': 'Leave rule value after the HR change takes effect.',
                                   'legacy_annotation': 'Leave rule value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new leave rule']},
             'PYGRWHDR.PYNEWMAR': {'business_description': 'Marital-status code value after the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Marital-status code value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new marital-status code']},
             'PYGRWHDR.PYNEWNAT': {'business_description': 'Nationality value after the HR change takes effect.',
                                   'legacy_annotation': 'Nationality value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new nationality']},
             'PYGRWHDR.PYNEWPMD': {'business_description': 'Payment mode value after the HR change takes effect.',
                                   'legacy_annotation': 'Payment mode value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new payment mode']},
             'PYGRWHDR.PYNEWPSG': {},
             'PYGRWHDR.PYNEWSTS': {'business_description': 'Employee status value after the HR change takes effect.',
                                   'legacy_annotation': 'Employee status value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new employee status']},
             'PYGRWHDR.PYNEWSUP': {'business_description': 'Supplementary pay or value value after the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Supplementary pay or value value after the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new supplementary pay or value']},
             'PYGRWHDR.PYNEWTCK': {},
             'PYGRWHDR.PYNEWTYP': {'business_description': 'Employee type value after the HR change takes effect.',
                                   'legacy_annotation': 'Employee type value after the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['new employee type']},
             'PYGRWHDR.PYNOOFDY': {},
             'PYGRWHDR.PYNOTIME': {'business_description': '"Notice time" — likely notice period in months (values '
                                                           '1–7 observed), relevant to resignation/termination doc '
                                                           'types.',
                                   'legacy_annotation': '"Notice time" — likely notice period in months (values 1–7 '
                                                        'observed), relevant to resignation/termination doc types.'},
             'PYGRWHDR.PYOLDACM': {'business_description': 'Accommodation code value immediately before the HR '
                                                           'change takes effect.',
                                   'legacy_annotation': 'Accommodation code value immediately before the HR change '
                                                        'takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old accommodation code']},
             'PYGRWHDR.PYOLDACN': {'business_description': 'Bank or account number value immediately before the HR '
                                                           'change takes effect.',
                                   'legacy_annotation': 'Bank or account number value immediately before the HR '
                                                        'change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old bank or account number']},
             'PYGRWHDR.PYOLDALR': {},
             'PYGRWHDR.PYOLDATN': {'business_description': 'Attendance rule or setting value immediately before the '
                                                           'HR change takes effect.',
                                   'legacy_annotation': 'Attendance rule or setting value immediately before the HR '
                                                        'change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old attendance rule or setting']},
             'PYGRWHDR.PYOLDBAS': {'business_description': 'Base pay value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Base pay value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old base pay']},
             'PYGRWHDR.PYOLDCAT': {'business_description': 'Employee category value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Employee category value immediately before the HR change '
                                                        'takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old employee category']},
             'PYGRWHDR.PYOLDCBK': {'business_description': 'Company bank value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Company bank value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old company bank']},
             'PYGRWHDR.PYOLDCHL': {'business_description': 'Children count or value value immediately before the HR '
                                                           'change takes effect.',
                                   'legacy_annotation': 'Children count or value value immediately before the HR '
                                                        'change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old children count or value']},
             'PYGRWHDR.PYOLDCUR': {'business_description': 'Currency value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Currency value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old currency']},
             'PYGRWHDR.PYOLDCYC': {'business_description': 'Payroll or employee cycle value immediately before the '
                                                           'HR change takes effect.',
                                   'legacy_annotation': 'Payroll or employee cycle value immediately before the HR '
                                                        'change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old payroll or employee cycle']},
             'PYGRWHDR.PYOLDDEP': {'business_description': 'Department value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Department value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old department']},
             'PYGRWHDR.PYOLDDES': {'business_description': 'Designation value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Designation value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old designation']},
             'PYGRWHDR.PYOLDDIV': {'business_description': 'Division value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Division value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old division']},
             'PYGRWHDR.PYOLDDPN': {'business_description': 'Dependent count or value value immediately before the HR '
                                                           'change takes effect.',
                                   'legacy_annotation': 'Dependent count or value value immediately before the HR '
                                                        'change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old dependent count or value']},
             'PYGRWHDR.PYOLDEBK': {'business_description': 'Employee bank value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Employee bank value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old employee bank']},
             'PYGRWHDR.PYOLDETY': {},
             'PYGRWHDR.PYOLDFPS': {},
             'PYGRWHDR.PYOLDGRD': {'business_description': 'Grade value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Grade value immediately before the HR change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old grade']},
             'PYGRWHDR.PYOLDGTR': {'business_description': 'Gratuity rule value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Gratuity rule value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old gratuity rule']},
             'PYGRWHDR.PYOLDLOC': {'business_description': 'Location code value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Location code value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old location code']},
             'PYGRWHDR.PYOLDLVR': {'business_description': 'Leave rule value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Leave rule value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old leave rule']},
             'PYGRWHDR.PYOLDMAR': {'business_description': 'Marital-status code value immediately before the HR '
                                                           'change takes effect.',
                                   'legacy_annotation': 'Marital-status code value immediately before the HR change '
                                                        'takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old marital-status code']},
             'PYGRWHDR.PYOLDNAT': {'business_description': 'Nationality value immediately before the HR change takes '
                                                           'effect.',
                                   'legacy_annotation': 'Nationality value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old nationality']},
             'PYGRWHDR.PYOLDPMD': {'business_description': 'Payment mode value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Payment mode value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old payment mode']},
             'PYGRWHDR.PYOLDPSG': {},
             'PYGRWHDR.PYOLDSTS': {'business_description': 'Employee status value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Employee status value immediately before the HR change '
                                                        'takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old employee status']},
             'PYGRWHDR.PYOLDSUP': {'business_description': 'Supplementary pay or value value immediately before the '
                                                           'HR change takes effect.',
                                   'legacy_annotation': 'Supplementary pay or value value immediately before the HR '
                                                        'change takes effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old supplementary pay or value']},
             'PYGRWHDR.PYOLDTCK': {},
             'PYGRWHDR.PYOLDTYP': {'business_description': 'Employee type value immediately before the HR change '
                                                           'takes effect.',
                                   'legacy_annotation': 'Employee type value immediately before the HR change takes '
                                                        'effect.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['old employee type']},
             'PYGRWHDR.PYOSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYGRWHDR.PYPRFLAG': {'business_description': 'Processed flag, mostly Y.',
                                   'legacy_annotation': 'Processed flag, mostly Y.'},
             'PYGRWHDR.PYREFERN': {'business_description': 'Reference text/number for the change document.',
                                   'legacy_annotation': 'Reference text/number for the change document.'},
             'PYGRWHDR.PYRLSDTE': {'business_description': 'Release date — likely when the document was '
                                                           'approved/released for processing.',
                                   'legacy_annotation': 'Release date — likely when the document was '
                                                        'approved/released for processing.'},
             'PYGRWHDR.PYRSGNDT': {'business_description': 'Resignation date.',
                                   'legacy_annotation': 'Resignation date. Populated for RS-type rows.'},
             'PYGRWHDR.PYRSGREF': {'business_description': 'Resignation reference — populated for RS-type rows.',
                                   'legacy_annotation': 'Resignation reference — populated for RS-type rows.'},
             'PYGRWHDR.PYRTDNON': {},
             'PYGRWHDR.PYSPLFLG': {'business_description': '"Special" flag — rare Y (7 rows), mostly N/null.',
                                   'legacy_annotation': '"Special" flag — rare Y (7 rows), mostly N/null. Low '
                                                        'signal, possibly marks unusual/manually-adjusted change '
                                                        'records.'},
             'PYGRWHDR.PYSUBTYP': {'business_description': 'Processing or application subtype of the HR change '
                                                           'document.',
                                   'legacy_annotation': 'Processing or application subtype of the HR change '
                                                        'document.',
                                   'semantic_role': 'status',
                                   'synonyms': ['HR change subtype'],
                                   'value_semantics': {'1': 'effective/applied record',
                                                       '2': 'draft/reversed/not-applied record'}},
             'PYGRWHDR.PYTSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYGRWHDR.REMARKSS': {'business_description': 'Free-text remarks (note the double-S, another schema '
                                                           'naming quirk).',
                                   'legacy_annotation': 'Free-text remarks (note the double-S, another schema naming '
                                                        'quirk).'},
             'PYHEDASN.OPRSTAMP': {'business_description': 'Created-by operator, audit operator, Operator Stamp .',
                                   'legacy_annotation': 'Created-by operator, audit operator, Operator Stamp . E.g., '
                                                        "'TANVER' on every row in this export — a single "
                                                        'administrator set up the entire tier structure.',
                                   'semantic_role': 'audit'},
             'PYHEDASN.PYASNCOD': {'business_description': 'Tier code, HT code, Assignment Code .',
                                   'legacy_annotation': 'Tier code, HT code, Assignment Code . E.g., HT001–HT009 — '
                                                        'the code referenced by PYLEVSTD.PYASNCOD/PYLEVSTP.PYEMPGRP '
                                                        'for leave-approval routing.'},
             'PYHEDASN.PYASNNAM': {'business_description': 'Role title, position name, Assignment Name .',
                                   'extended_annotation': 'Role title, position name, Assignment Name . E.g., the '
                                                          'human-readable role label — "C.T.O (TECH)", "HEAD OF '
                                                          'DIVISION (TECH)", "TEAM LEADER (TECH)", "OTHER THAN '
                                                          'HEAD/TEAM LEADER (TECH)", "C.E.O", "H.R.D", and the '
                                                          'General-track equivalents. One value ("OTHER THAN '
                                                          'HEAD/LEAM LEADER (GEN)", HT009) has a typo in the source '
                                                          'data ("LEAM" for "TEAM") — worth knowing so a text match '
                                                          "on the correct spelling doesn't silently miss this row.",
                                   'legacy_annotation': 'Role title, position name, Assignment Name . E.g., the '
                                                        'human-readable role label — "C.T.O (TECH)", "HEAD OF '
                                                        'DIVISION (TECH)", "TEAM LEADER (TECH)", "OTHER THAN '
                                                        'HEAD/TEAM LEADER (TECH)", "C.E.O", "H.R.D", and the '
                                                        'General-track equivalents. One value ("OTHER THAN HEAD/LEAM '
                                                        'LEADER (GEN)", HT009) has a typo in the source data ("LEAM" '
                                                        'for "TEAM") — worth knowing so a text match on the correct '
                                                        "spelling doesn't silently miss this row."},
             'PYHEDASN.PYASNSRL': {'business_description': 'Assignment sequence, Serial Number .',
                                   'legacy_annotation': 'Assignment sequence, Serial Number . E.g., constant 1 '
                                                        'across every row in this export — no repeated/versioned '
                                                        "tiers observed, so this column's full range of use is "
                                                        'unconfirmed.'},
             'PYHEDASN.PYASNTYP': {'business_description': 'Role type, assignment category, Assignment Type .',
                                   'legacy_annotation': "Role type, assignment category, Assignment Type . E.g., 'H' "
                                                        '(Head/hierarchical tier — division-scoped roles, 8 rows) or '
                                                        "'O' (Organizational — company-wide roles not scoped to any "
                                                        'division: CEO, HRD, 2 rows).'},
             'PYHEDASN.PYCOMCDE': {'business_description': 'Company, entity, tenant code, Company Code .',
                                   'legacy_annotation': "Company, entity, tenant code, Company Code . E.g., '200' (8 "
                                                        "rows) or '100' (2 rows, both HT005/CEO — confirms the two "
                                                        'companies have separate CEO records under the same tier '
                                                        'code)',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYHEDASN.PYDIFCDE': {'business_description': 'Headship code, functional-head code, Differentiator Code '
                                                           '.',
                                   'extended_annotation': 'Headship code, functional-head code, Differentiator Code '
                                                          '. E.g., FD003 (CTO), FD002 (Head of Division), FD001 '
                                                          '(Team Leader), GR000 (the two "Other than Head/Team '
                                                          'Leader" catch-all rows — a sentinel, not a real headship '
                                                          'code), null (the two Organizational-type rows, CEO/HRD, '
                                                          "which don't use the FD scheme at all).",
                                   'legacy_annotation': 'Headship code, functional-head code, Differentiator Code . '
                                                        'E.g., FD003 (CTO), FD002 (Head of Division), FD001 (Team '
                                                        'Leader), GR000 (the two "Other than Head/Team Leader" '
                                                        'catch-all rows — a sentinel, not a real headship code), '
                                                        'null (the two Organizational-type rows, CEO/HRD, which '
                                                        "don't use the FD scheme at all)."},
             'PYHEDASN.PYDIVCAT': {'business_description': 'Division category, track, Division Category .',
                                   'legacy_annotation': "Division category, track, Division Category . E.g., 'T' "
                                                        "(Tech track: HT001–004) or 'G' (General track: "
                                                        'HT006,007,009), null on the two Organizational rows '
                                                        '(CEO/HRD apply across both tracks).'},
             'PYHEDASN.PYEMPCDE': {'business_description': 'Employee ID, staff code, worker code, Employee Code .',
                                   'extended_annotation': 'Employee ID, staff code, worker code, Employee Code . '
                                                          "E.g., populated only on the two PYASNTYP='O' "
                                                          '(Organizational) rows — 000005 (H.R.D) and 000386/000442 '
                                                          "(C.E.O., one per company). Null on all 'H'-type rows, "
                                                          'since those are role definitions scoped by division '
                                                          'rather than a single fixed person.',
                                   'legacy_annotation': 'Employee ID, staff code, worker code, Employee Code . E.g., '
                                                        "populated only on the two PYASNTYP='O' (Organizational) "
                                                        'rows — 000005 (H.R.D) and 000386/000442 (C.E.O., one per '
                                                        "company). Null on all 'H'-type rows, since those are role "
                                                        'definitions scoped by division rather than a single fixed '
                                                        'person.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYHEDASN.PYGRPTYP': {'business_description': 'Group-level flag, Group Type .',
                                   'extended_annotation': "Group-level flag, Group Type . E.g., 'Y' only on the two "
                                                          "Organizational-type rows (CEO, HRD), 'N' on all "
                                                          'division-scoped Head/Team-Leader/Other rows. Likely '
                                                          'distinguishes "applies as a single company-wide group '
                                                          'role" from "applies per-division" — largely redundant '
                                                          'with PYASNTYP in this data, but kept as its own column in '
                                                          'the schema.',
                                   'legacy_annotation': "Group-level flag, Group Type . E.g., 'Y' only on the two "
                                                        "Organizational-type rows (CEO, HRD), 'N' on all "
                                                        'division-scoped Head/Team-Leader/Other rows. Likely '
                                                        'distinguishes "applies as a single company-wide group role" '
                                                        'from "applies per-division" — largely redundant with '
                                                        'PYASNTYP in this data, but kept as its own column in the '
                                                        'schema.'},
             'PYHEDASN.PYSELTYP': {'business_description': 'Selection type, assignment mode, Selection Type .',
                                   'extended_annotation': 'Selection type, assignment mode, Selection Type . E.g., '
                                                          "'F' on the six real Head/Team-Leader roles "
                                                          '(HT001,002,003,006,007) — likely "Fixed/Formal," a '
                                                          "genuine designated leadership slot; 'D' on the two "
                                                          '"Other than Head/Team Leader" rows (HT004,HT009) — likely '
                                                          '"Default," a residual catch-all bucket rather than a real '
                                                          'appointment; null on the two Organizational rows. Strong '
                                                          'naming correlation with the role labels supports this '
                                                          'reading.',
                                   'legacy_annotation': "Selection type, assignment mode, Selection Type . E.g., 'F' "
                                                        'on the six real Head/Team-Leader roles '
                                                        '(HT001,002,003,006,007) — likely "Fixed/Formal," a genuine '
                                                        'designated leadership slot; \'D\' on the two "Other than '
                                                        'Head/Team Leader" rows (HT004,HT009) — likely "Default," a '
                                                        'residual catch-all bucket rather than a real appointment; '
                                                        'null on the two Organizational rows. Strong naming '
                                                        'correlation with the role labels supports this reading.'},
             'PYHEDASN.TIMSTAMP': {'business_description': 'Creation timestamp, audit timestamp, Timestamp .',
                                   'legacy_annotation': 'Creation timestamp, audit timestamp, Timestamp . E.g., all '
                                                        "rows dated 12/Sep/18 except one later addition (000442's "
                                                        'CEO row, undated separately in this sample but consistent '
                                                        'with the batch).',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYHEDDIF.OPRSTAMP': {'business_description': 'Created-by operator, audit operator, Operator Stamp.',
                                   'legacy_annotation': 'Created-by operator, audit operator, Operator Stamp. E.g., '
                                                        'mostly SYSTEM (batch-assigned) with several individual '
                                                        'operator codes (000237, 000472, TANVER) for '
                                                        'manually-entered appointments.',
                                   'semantic_role': 'audit'},
             'PYHEDDIF.PYCOMCDE': {'business_description': 'Company, entity, tenant code, Company Code',
                                   'legacy_annotation': 'Company, entity, tenant code, Company Code',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYHEDDIF.PYDEPCDE': {'business_description': 'Department code, Department Code .',
                                   'legacy_annotation': "Department code, Department Code . E.g., constant '201' "
                                                        'across all 57 rows — the same company-wide department '
                                                        'constant seen throughout this schema.'},
             'PYHEDDIF.PYDIVCDE': {'business_description': 'Division code, Division Code .',
                                   'extended_annotation': 'Division code, Division Code . E.g., a specific PYCODMAS '
                                                          'DV-composite code (38 rows, always paired with FD001/Team '
                                                          "Leader) or the sentinel 'ALL' (17 rows, mostly paired "
                                                          'with FD002/Head of Division, plus the two FD003/FD004 '
                                                          'company-wide rows). Composite code → PYCODMAS '
                                                          "PYHDRCDE='DV' when not 'ALL'",
                                   'legacy_annotation': 'Division code, Division Code . E.g., a specific PYCODMAS '
                                                        'DV-composite code (38 rows, always paired with FD001/Team '
                                                        "Leader) or the sentinel 'ALL' (17 rows, mostly paired with "
                                                        'FD002/Head of Division, plus the two FD003/FD004 '
                                                        "company-wide rows). Composite code → PYCODMAS PYHDRCDE='DV' "
                                                        "when not 'ALL'"},
             'PYHEDDIF.PYEFFDTE': {'business_description': 'Effective date, appointment start date, Effective Date .',
                                   'legacy_annotation': 'Effective date, appointment start date, Effective Date . '
                                                        'E.g., when this headship appointment began — genuinely '
                                                        'date-ranged, not a static fact; confirmed reassignment over '
                                                        'time.'},
             'PYHEDDIF.PYEMPCDE': {'business_description': 'Employee ID, staff code, worker code, Employee Code .',
                                   'extended_annotation': 'Employee ID, staff code, worker code, Employee Code . '
                                                          'Some employees hold multiple simultaneous or sequential '
                                                          'appointments (e.g. 000032 appears 3 times across '
                                                          'different grades/divisions/dates; 000160 holds two '
                                                          'concurrent FD001 appointments over different divisions on '
                                                          'the same effective date).',
                                   'legacy_annotation': 'Employee ID, staff code, worker code, Employee Code . Some '
                                                        'employees hold multiple simultaneous or sequential '
                                                        'appointments (e.g. 000032 appears 3 times across different '
                                                        'grades/divisions/dates; 000160 holds two concurrent FD001 '
                                                        'appointments over different divisions on the same effective '
                                                        'date).',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYHEDDIF.PYEXPDTE': {'business_description': 'Expiry date, appointment end date, Expiry Date .',
                                   'legacy_annotation': 'Expiry date, appointment end date, Expiry Date . E.g., when '
                                                        'this appointment ended — null for currently-active '
                                                        'appointments (most rows), populated for closed ones.'},
             'PYHEDDIF.PYFUNDES': {'business_description': 'Functional headship code, role code, Functional '
                                                           'Designation .',
                                   'legacy_annotation': 'Functional headship code, role code, Functional Designation '
                                                        '. E.g., FD001 (38 rows, Team Leader), FD002 (Head of '
                                                        'Division), FD003 ( C.T.O.), FD004 (C.E.O.) — decodes via '
                                                        'PYHEDASN.PYDIFCDE or PYCODMAS.PYHDRCDE.'},
             'PYHEDDIF.PYGRDCDE': {'business_description': 'Grade code, grade scope, Grade Code .',
                                   'extended_annotation': 'Grade code, grade scope, Grade Code . E.g., either a '
                                                          'specific PYCODMAS GR-composite code (matching the '
                                                          "appointee's own grade) or the sentinel 'ALL' (14 rows, "
                                                          'paired with FD002/Head-of-Division appointments spanning '
                                                          "multiple grades). Composite code → PYCODMAS PYHDRCDE='GR' "
                                                          "when not 'ALL'.",
                                   'legacy_annotation': 'Grade code, grade scope, Grade Code . E.g., either a '
                                                        'specific PYCODMAS GR-composite code (matching the '
                                                        "appointee's own grade) or the sentinel 'ALL' (14 rows, "
                                                        'paired with FD002/Head-of-Division appointments spanning '
                                                        "multiple grades). Composite code → PYCODMAS PYHDRCDE='GR' "
                                                        "when not 'ALL'."},
             'PYHEDDIF.PYSTATUS': {'business_description': 'Record status, Status.',
                                   'legacy_annotation': 'Record status, Status. Declared but unused in this export'},
             'PYHEDDIF.TIMSTAMP': {'business_description': 'Creation timestamp, audit timestamp, Timestamp .',
                                   'legacy_annotation': 'Creation timestamp, audit timestamp, Timestamp . E.g., the '
                                                        'date/time this appointment record was created — spans 2018 '
                                                        "through 2025, consistent with PYEFFDTE's range.",
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYHOLTAB.OPRSTAMP': {'business_description': 'Operator code of the user who last modified the holiday '
                                                           'record.',
                                   'legacy_annotation': 'Operator code of the user who last modified the holiday '
                                                        'record.',
                                   'semantic_role': 'audit'},
             'PYHOLTAB.PYCOMCDE': {'business_description': 'Company code identifying the organization the holiday '
                                                           'applies to.',
                                   'legacy_annotation': 'Company code identifying the organization the holiday '
                                                        'applies to.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYHOLTAB.PYHOLDES': {'business_description': 'Text description of the holiday (e.g., "Independence '
                                                           'Day").',
                                   'legacy_annotation': 'Text description of the holiday (e.g., "Independence '
                                                        'Day").'},
             'PYHOLTAB.PYHOLDTE': {'business_description': 'The calendar date of the holiday period.',
                                   'legacy_annotation': 'The calendar date of the holiday period.'},
             'PYHOLTAB.TIMSTAMP': {'business_description': 'Timestamp of when the holiday record was last updated.',
                                   'legacy_annotation': 'Timestamp of when the holiday record was last updated. When '
                                                        'the date was inserted and updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLATDTL.OPRSTAMP': {'business_description': 'Operator/User Stamp.',
                                   'legacy_annotation': 'Operator/User Stamp. Identifier of the user, operator, '
                                                        'batch process, or system account that '
                                                        'created/processed/last maintained the record. Values '
                                                        'include identifiers such as 000005, 000094, and SYSTEM.',
                                   'semantic_role': 'audit'},
             'PYLATDTL.PYABSLDD': {'business_description': 'Absence Salary Deduction Days.',
                                   'legacy_annotation': 'Absence Salary Deduction Days. Number of salary/pay days '
                                                        'actually deducted because of employee absence during the '
                                                        'payroll period. This can differ from PYTOTABS because not '
                                                        'every absence is necessarily salary-deductible.'},
             'PYLATDTL.PYATNFLG': {'business_description': 'Attendance Processing Flag.',
                                   'extended_annotation': 'Attendance Processing Flag. Legacy attendance-related '
                                                          'processing/status flag. Y, N, and null values occur. It '
                                                          'likely indicates whether attendance data was available, '
                                                          'processed, or considered for payroll, but its precise '
                                                          'business semantics cannot be determined confidently from '
                                                          'this table alone.',
                                   'legacy_annotation': 'Attendance Processing Flag. Legacy attendance-related '
                                                        'processing/status flag. Y, N, and null values occur. It '
                                                        'likely indicates whether attendance data was available, '
                                                        'processed, or considered for payroll, but its precise '
                                                        'business semantics cannot be determined confidently from '
                                                        'this table alone.'},
             'PYLATDTL.PYCLSDTE': {'business_description': 'Payroll Attendance Period Closing Date.',
                                   'legacy_annotation': 'Payroll Attendance Period Closing Date. Closing/end date of '
                                                        'the attendance period used for salary processing and '
                                                        'attendance deduction calculations.'},
             'PYLATDTL.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code. Identifies the company/legal entity under '
                                                        "which the employee's payroll attendance record is "
                                                        'processed.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLATDTL.PYDDONLT': {'business_description': 'Deduction Days on Late.',
                                   'legacy_annotation': 'Deduction Days on Late. Configured number of salary days to '
                                                        'deduct when the applicable lateness threshold/rule is '
                                                        'reached. The supplied dataset contains 1 throughout, '
                                                        'indicating one deduction day per applicable late-deduction '
                                                        'unit.'},
             'PYLATDTL.PYDEPCDE': {'business_description': 'Department Code.',
                                   'legacy_annotation': "Department Code. Value '201' throughout — consistent with "
                                                        "every other table's near-universal department constant."},
             'PYLATDTL.PYDIVCDE': {'business_description': 'Division Code.',
                                   'legacy_annotation': "Division Code. Code representing the employee's "
                                                        'organizational division/unit during the payroll period, '
                                                        'DV-prefixed composite e.g. DV162, DV294, DV0310.'},
             'PYLATDTL.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code. Unique/reference code identifying the '
                                                        'employee whose monthly attendance and payroll-deduction '
                                                        'information is recorded.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLATDTL.PYGRDCDE': {'business_description': 'Employee Grade Code.',
                                   'legacy_annotation': "Employee Grade Code. Code representing the employee's "
                                                        'HR/payroll grade during the salary period, e.g. GR001, '
                                                        'GR011, GR034'},
             'PYLATDTL.PYLTSLDD': {'business_description': 'Late Salary Deduction Days.',
                                   'legacy_annotation': 'Late Salary Deduction Days. Number of salary/pay days '
                                                        'actually deducted because of late attendance for the '
                                                        'employee during the payroll period. This is a calculated '
                                                        'result and is normally derived from lateness counts and '
                                                        'payroll deduction rules.'},
             'PYLATDTL.PYNOOFLT': {'business_description': 'Number of Lates per Deduction / Late Threshold.',
                                   'legacy_annotation': 'Number of Lates per Deduction / Late Threshold. Configured '
                                                        'number of late-attendance occurrences used as the threshold '
                                                        'or interval for calculating salary deduction due to '
                                                        'lateness. Most records use 5; older records also use 3.'},
             'PYLATDTL.PYSALMON': {'business_description': 'Payroll Period Month Number/ Salary Month.',
                                   'legacy_annotation': 'Payroll Period Month Number/ Salary Month. Payroll/salary '
                                                        'month number, from 1 to 12, for which the attendance '
                                                        'summary and deductions are calculated.'},
             'PYLATDTL.PYSALYER': {'business_description': 'Payroll Period Year/ Salary Year.',
                                   'legacy_annotation': 'Payroll Period Year/ Salary Year. Payroll/salary year '
                                                        "associated with PYSALMON. Table's actual coverage: "
                                                        '2015–2023, with 2021 missing entirely and nothing from 2024 '
                                                        'onward.'},
             'PYLATDTL.PYSLDDAB': {'business_description': 'Salary Deduction for Absence Flag.',
                                   'extended_annotation': 'Salary Deduction for Absence Flag. Indicates whether '
                                                          'absence is subject/eligible to salary deduction for this '
                                                          'record or payroll configuration. Y generally enables '
                                                          'absence-related salary deduction; N generally prevents '
                                                          'it. Other business rules or exemptions may still result '
                                                          'in zero deduction when the flag is Y.',
                                   'legacy_annotation': 'Salary Deduction for Absence Flag. Indicates whether '
                                                        'absence is subject/eligible to salary deduction for this '
                                                        'record or payroll configuration. Y generally enables '
                                                        'absence-related salary deduction; N generally prevents it. '
                                                        'Other business rules or exemptions may still result in zero '
                                                        'deduction when the flag is Y.'},
             'PYLATDTL.PYSLDDFL': {'business_description': 'Late Salary Deduction Flag.',
                                   'legacy_annotation': 'Late Salary Deduction Flag. Indicates whether salary '
                                                        'deduction due to late attendance is enabled/applicable. '
                                                        'When this flag is N, PYLTSLDD is almost always zero in the '
                                                        'supplied data.'},
             'PYLATDTL.PYSTRDTE': {'business_description': 'Payroll Attendance Period Start Date.',
                                   'legacy_annotation': 'Payroll Attendance Period Start Date. Start date of the '
                                                        'attendance period considered when calculating the '
                                                        "employee's payroll attendance, lateness, absence, and "
                                                        'related deductions. It may begin in the previous calendar '
                                                        'month.'},
             'PYLATDTL.PYTOTABS': {'business_description': 'Total Absence Days.',
                                   'legacy_annotation': 'Total Absence Days. Total absence days/attendance units '
                                                        'recorded for the employee during the payroll attendance '
                                                        'period. This is the raw absence quantity and does not '
                                                        'necessarily equal the number of salary-deducted absence '
                                                        'days.'},
             'PYLATDTL.PYTOTDEC': {'business_description': 'Total Salary Deduction Days, Total deduction days, '
                                                           'payroll deduction days, attendance deduction days, '
                                                           'salary deduction days.',
                                   'extended_annotation': 'Total Salary Deduction Days, Total deduction days, '
                                                          'payroll deduction days, attendance deduction days, salary '
                                                          'deduction days.  Total attendance-related salary '
                                                          'deduction days for the employee. In the complete supplied '
                                                          'dataset this equals Late Salary Deduction Days + Absence '
                                                          'Salary Deduction Days, i.e. PYLTSLDD + PYABSLDD.',
                                   'legacy_annotation': 'Total Salary Deduction Days, Total deduction days, payroll '
                                                        'deduction days, attendance deduction days, salary deduction '
                                                        'days.  Total attendance-related salary deduction days for '
                                                        'the employee. In the complete supplied dataset this equals '
                                                        'Late Salary Deduction Days + Absence Salary Deduction Days, '
                                                        'i.e. PYLTSLDD + PYABSLDD.'},
             'PYLATDTL.PYTOTLAT': {'business_description': 'Total Late Occurrences.',
                                   'extended_annotation': 'Total Late Occurrences. Total number of late-attendance '
                                                          'occurrences recorded for the employee during the payroll '
                                                          'attendance period. This appears to be an occurrence count '
                                                          'rather than late minutes.  Genuinely useful for pre-2024 '
                                                          'payroll-period questions; not usable for 2024+.',
                                   'legacy_annotation': 'Total Late Occurrences. Total number of late-attendance '
                                                        'occurrences recorded for the employee during the payroll '
                                                        'attendance period. This appears to be an occurrence count '
                                                        'rather than late minutes.  Genuinely useful for pre-2024 '
                                                        'payroll-period questions; not usable for 2024+.'},
             'PYLATDTL.TIMSTAMP': {'business_description': 'Record Timestamp.',
                                   'legacy_annotation': 'Record Timestamp. Date/time audit field recording when the '
                                                        'row was created, processed, or last updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVAPR.OPRSTAMP': {'business_description': 'Processing User / Operator.',
                                   'legacy_annotation': 'Processing User / Operator. Identifier of the user, HR '
                                                        'operator, system account, or process that created/posted '
                                                        'the approved leave record.',
                                   'semantic_role': 'audit'},
             'PYLEVAPR.PYAPPDTE': {'business_description': 'Leave application date.',
                                   'extended_annotation': 'Leave Application Date. Date associated with the '
                                                          "employee's leave application/request. It identifies the "
                                                          'application together with employee, leave type and '
                                                          'requested leave dates. The data contains both advance and '
                                                          'retrospective applications, so this should not be '
                                                          'interpreted as the leave start date.',
                                   'legacy_annotation': 'Leave application date.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'event_date'},
             'PYLEVAPR.PYAVILFL': {'business_description': 'LFA Availability / Activation Flag.',
                                   'extended_annotation': 'LFA Availability / Activation Flag. Availability or '
                                                          'activation indicator used primarily for LFA-linked leave '
                                                          'processing. For LFA records, a value of Y causes the '
                                                          "approved leave to affect the employee's leave balance; a "
                                                          'transition from N to Y also triggers the balance update. '
                                                          'N/null therefore appears to represent an LFA record that '
                                                          'has not yet become available/activated for that '
                                                          'processing step.',
                                   'legacy_annotation': 'LFA Availability / Activation Flag. Availability or '
                                                        'activation indicator used primarily for LFA-linked leave '
                                                        'processing. For LFA records, a value of Y causes the '
                                                        "approved leave to affect the employee's leave balance; a "
                                                        'transition from N to Y also triggers the balance update. '
                                                        'N/null therefore appears to represent an LFA record that '
                                                        'has not yet become available/activated for that processing '
                                                        'step.'},
             'PYLEVAPR.PYCLSDTE': {'business_description': 'Effective or approved leave end date.',
                                   'legacy_annotation': 'Effective or approved leave end date.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'effective_to'},
             'PYLEVAPR.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code. Identifies the company/legal entity under '
                                                        'which the employee and leave approval belong. Used together '
                                                        'with the employee code to identify the employee within the '
                                                        'HR system.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVAPR.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code. Identifier of the employee whose leave '
                                                        'application has been approved/finalized.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLEVAPR.PYENDDTE': {'business_description': 'Requested leave end date.',
                                   'legacy_annotation': 'Requested leave end date.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'effective_to'},
             'PYLEVAPR.PYFRMDTE': {'business_description': 'Requested leave start date.',
                                   'legacy_annotation': 'Requested leave start date.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'effective_from'},
             'PYLEVAPR.PYLEVCDE': {'business_description': 'Leave policy or balance code.',
                                   'extended_annotation': 'Leave Balance / Policy Code. Internal leave code used to '
                                                          'identify the leave entitlement or leave-balance bucket '
                                                          'against which the approved leave is charged. The trigger '
                                                          "matches this code against the employee's assigned leave "
                                                          'rule in PYLEVDEF and updates PYLEVMST. It is related to, '
                                                          'but not necessarily identical to, the business leave type '
                                                          'in PYLEVTYP. JOIN PATTERN — value is a concatenation of '
                                                          'two PYCODMAS columns. MUST join as: `JOIN PYCODMAS cm ON '
                                                          'cm.PYHDRCDE || cm.PYSOFCDE ` = <alias>.<COLUMN>`',
                                   'legacy_annotation': 'Leave policy or balance code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['leave code'],
                                   'value_semantics': {'code_domain': 'LV'}},
             'PYLEVAPR.PYLEVTYP': {'business_description': 'Business leave type on the finalized leave record.',
                                   'legacy_annotation': 'Business leave type on the finalized leave record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['leave type']},
             'PYLEVAPR.PYLFAAMT': {'business_description': 'Leave Fare Assistance Amount.',
                                   'legacy_annotation': 'Leave Fare Assistance Amount. Reserved field intended to '
                                                        'store an amount associated with Leave Fare Assistance.'},
             'PYLEVAPR.PYLFAFLG': {'business_description': 'Leave Fare Assistance (LFA) Flag.',
                                   'extended_annotation': 'Leave Fare Assistance (LFA) Flag. Indicates whether the '
                                                          "approved leave is associated with the employee's Leave "
                                                          'Fare Assistance (LFA) entitlement/benefit. Y indicates an '
                                                          'LFA-linked leave; N indicates ordinary leave without LFA '
                                                          'processing. In the supplied data, LFA-linked records are '
                                                          'associated with EL001 Earned Leave.',
                                   'legacy_annotation': 'Leave Fare Assistance (LFA) Flag. Indicates whether the '
                                                        "approved leave is associated with the employee's Leave Fare "
                                                        'Assistance (LFA) entitlement/benefit. Y indicates an '
                                                        'LFA-linked leave; N indicates ordinary leave without LFA '
                                                        'processing. In the supplied data, LFA-linked records are '
                                                        'associated with EL001 Earned Leave.'},
             'PYLEVAPR.PYSTRDTE': {'business_description': 'Effective or approved leave start date.',
                                   'legacy_annotation': 'Effective or approved leave start date.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'effective_from'},
             'PYLEVAPR.PYTAXFLG': {'business_description': 'Tax Applicability Flag.',
                                   'legacy_annotation': 'Tax Applicability Flag. Legacy tax-related flag associated '
                                                        'with the leave/LFA record. Defaults to N, and every '
                                                        'supplied record currently contains N.'},
             'PYLEVAPR.TIMSTAMP': {'business_description': 'Approval Record Processing Timestamp.',
                                   'legacy_annotation': 'Approval Record Processing Timestamp. Audit timestamp '
                                                        'showing when the approved leave record was inserted, '
                                                        'processed, or last maintained in this table. Useful for '
                                                        'queries about when a leave approval was recorded or '
                                                        'processed.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVBAL.OPRSTAMP': {'business_description': 'Processing User / Operator.',
                                   'legacy_annotation': 'Processing User / Operator. Identifier of the user, system '
                                                        'account, or process that performed the leave-balance '
                                                        'calculation/update.',
                                   'semantic_role': 'audit'},
             'PYLEVBAL.PYADVAVL': {'business_description': 'Advance Leave Availed.',
                                   'legacy_annotation': 'Advance Leave Availed. Number of leave days already taken '
                                                        'or availed in advance against this calculated entitlement. '
                                                        'The trigger subtracts this amount from PYCURBAL when '
                                                        "setting the employee's available yearly leave balance."},
             'PYLEVBAL.PYCALDTE': {'business_description': 'Leave Balance Calculation Date.',
                                   'legacy_annotation': 'Leave Balance Calculation Date. Effective calculation date '
                                                        'or cut-off date for the leave-balance calculation. Used to '
                                                        "identify when the employee's balance for the leave year was "
                                                        'calculated. Ranges from 31-Dec-2010 to 30-Jun-2026.'},
             'PYLEVBAL.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code. Identifies the company/legal entity to which '
                                                        'the employee leave-balance calculation belongs.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVBAL.PYCURBAL': {'business_description': 'Calculated Current Leave Balance.',
                                   'legacy_annotation': 'Calculated Current Leave Balance. Resulting leave balance '
                                                        'after applying the opening balance, yearly entitlement and '
                                                        'applicable leave-balance rules such as limits or caps. This '
                                                        'is the calculated balance used to update the operational '
                                                        'leave master.'},
             'PYLEVBAL.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code. Identifies the employee whose leave balance '
                                                        'is being calculated.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLEVBAL.PYJOCODE': {'business_description': 'Job Confirmation / Leave Eligibility Date.',
                                   'extended_annotation': 'Job Confirmation / Leave Eligibility Date. Probable '
                                                          'employment confirmation or eligibility-related date used '
                                                          'when calculating leave entitlement for newer employees. '
                                                          'It is stored as a DATE and is often later than the '
                                                          'joining date. Exact business terminology should be '
                                                          'confirmed from PYEMPMAS.',
                                   'legacy_annotation': 'Job Confirmation / Leave Eligibility Date. Probable '
                                                        'employment confirmation or eligibility-related date used '
                                                        'when calculating leave entitlement for newer employees. It '
                                                        'is stored as a DATE and is often later than the joining '
                                                        'date. Exact business terminology should be confirmed from '
                                                        'PYEMPMAS.'},
             'PYLEVBAL.PYJOINDT': {'business_description': 'Employee Joining Date.',
                                   'legacy_annotation': "Employee Joining Date. Employee's joining date captured "
                                                        'when the balance calculation depends on employment tenure '
                                                        "or a newly joined employee's entitlement. Mostly null in "
                                                        'historical annual calculations but populated in newer '
                                                        'employee-specific accrual records.'},
             'PYLEVBAL.PYLEVCDE': {'business_description': 'Leave Code.',
                                   'extended_annotation': 'Leave Code. Identifies the leave entitlement/balance '
                                                          "category for which the employee's balance is calculated, "
                                                          'such as LV001, LV003, or LV013. JOIN PATTERN — value is a '
                                                          'concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'Leave Code. Identifies the leave entitlement/balance '
                                                        "category for which the employee's balance is calculated, "
                                                        'such as LV001, LV003, or LV013. JOIN PATTERN — value is a '
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYLEVBAL.PYLEVYER': {'business_description': 'Leave Year.',
                                   'legacy_annotation': 'Leave Year. Year to which the leave balance calculation or '
                                                        'entitlement allocation relates. It is the leave/accrual '
                                                        'year and does not necessarily equal the calendar year in '
                                                        'which the record was processed.'},
             'PYLEVBAL.PYOPNBAL': {'business_description': 'Opening Leave Balance.',
                                   'extended_annotation': 'Opening Leave Balance. Leave balance brought into the '
                                                          "calculation before the current year's entitlement/accrual "
                                                          'is applied. Typically represents prior available or '
                                                          'carried-forward leave and can be negative where prior '
                                                          'leave usage exceeded the available balance.',
                                   'legacy_annotation': 'Opening Leave Balance. Leave balance brought into the '
                                                        "calculation before the current year's entitlement/accrual "
                                                        'is applied. Typically represents prior available or '
                                                        'carried-forward leave and can be negative where prior leave '
                                                        'usage exceeded the available balance.'},
             'PYLEVBAL.PYPRCDTE': {'business_description': 'Leave Balance Processing Date.',
                                   'legacy_annotation': 'Leave Balance Processing Date. Date associated with '
                                                        'processing the leave-balance calculation. Usually close to '
                                                        'PYCALDTE and represents the processing date for the '
                                                        'accrual/balance operation.'},
             'PYLEVBAL.PYRSVBAL': {'business_description': 'Reserved / Excess Leave Balance.',
                                   'legacy_annotation': 'Reserved / Excess Leave Balance. Portion of the calculated '
                                                        'leave balance held separately as reserved balance, '
                                                        'typically when the combined opening and yearly balance '
                                                        'exceeds the allowed current-balance limit.'},
             'PYLEVBAL.PYUPDFLG': {'business_description': 'Leave Master Update Flag.',
                                   'legacy_annotation': 'Leave Master Update Flag. Indicates whether this calculated '
                                                        'balance should update the operational employee leave '
                                                        'master. The trigger runs only when this flag is Y.'},
             'PYLEVBAL.PYYERBAL': {'business_description': 'Yearly Leave Entitlement / Accrual.',
                                   'legacy_annotation': 'Yearly Leave Entitlement / Accrual. Number of leave days '
                                                        'allocated or accrued for the employee for the specified '
                                                        'leave code and leave year according to applicable employee '
                                                        'leave rules.'},
             'PYLEVBAL.TIMSTAMP': {'business_description': 'Processing Timestamp.',
                                   'legacy_annotation': 'Processing Timestamp. Audit timestamp showing when the '
                                                        'balance calculation record was created or processed.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVDEF.COMPCODE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVDEF.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYLEVDEF.PYEFFLEV': {},
             'PYLEVDEF.PYLEVCDE': {'business_description': 'Leave code available to employees assigned this rule.',
                                   'legacy_annotation': 'Leave code available to employees assigned this rule.',
                                   'semantic_role': 'code',
                                   'synonyms': ['eligible leave', 'allowed leave', 'leave entitlement code'],
                                   'value_semantics': {'code_domain': 'LV'}},
             'PYLEVDEF.PYLNKLEV': {'business_description': 'Optional linked or fallback leave code.',
                                   'legacy_annotation': 'Optional linked or fallback leave code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['linked leave', 'fallback leave']},
             'PYLEVDEF.PYNEGCHK': {'business_description': 'Flag controlling the rule treatment or checking of '
                                                           'negative leave balance.',
                                   'legacy_annotation': 'Flag controlling the rule treatment or checking of negative '
                                                        'leave balance.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['negative leave check']},
             'PYLEVDEF.PYRTDNON': {},
             'PYLEVDEF.RULECODE': {'business_description': 'Leave-rule identifier assigned to employees through '
                                                           'PYEMPMAS.PYLEVRUL.',
                                   'legacy_annotation': 'Leave-rule identifier assigned to employees through '
                                                        'PYEMPMAS.PYLEVRUL.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['leave rule', 'leave policy']},
             'PYLEVDEF.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVDTL.OPRSTAMP': {'business_description': 'Row creation/last-touch operator.',
                                   'legacy_annotation': 'Row creation/last-touch operator.',
                                   'semantic_role': 'audit'},
             'PYLEVDTL.PY001DTE': {'business_description': 'Substitute 1 Response Date.',
                                   'legacy_annotation': 'Substitute 1 Response Date. This indicates when substitute '
                                                        '1 responded.'},
             'PYLEVDTL.PY001FLG': {'business_description': 'Substitute 1 Agreement Flag.',
                                   'legacy_annotation': 'Substitute 1 Agreement  Flag. Y/N — whether the nominated '
                                                        'substitute 1 agreed to cover.'},
             'PYLEVDTL.PY002DTE': {'business_description': 'Substitute 2 Response Date.',
                                   'legacy_annotation': 'Substitute 2 Response Date. This indicates when substitute '
                                                        '2 responded.'},
             'PYLEVDTL.PY002FLG': {'business_description': 'Substitute 1 Agreement Flag.',
                                   'legacy_annotation': 'Substitute 1 Agreement  Flag. Y/N — whether the nominated '
                                                        'substitute 2 agreed to cover.'},
             'PYLEVDTL.PY003DTE': {'business_description': 'Substitute 3 Response Date.',
                                   'legacy_annotation': 'Substitute 3 Response Date. This indicates when substitute '
                                                        '3 responded.'},
             'PYLEVDTL.PY003FLG': {'business_description': 'Substitute 3 Agreement Flag.',
                                   'legacy_annotation': 'Substitute 3 Agreement Flag. Y/N — whether the nominated '
                                                        'substitute 3 agreed to cover.'},
             'PYLEVDTL.PY004DTE': {'business_description': 'Substitute 4 Response Date.',
                                   'legacy_annotation': 'Substitute 4 Response Date. This indicates when substitute '
                                                        '4 responded.'},
             'PYLEVDTL.PY004FLG': {'business_description': 'Substitute 4 Agreement Flag.',
                                   'legacy_annotation': 'Substitute 4 Agreement Flag. Y/N — whether the nominated '
                                                        'substitute 4 agreed to cover.'},
             'PYLEVDTL.PY005DTE': {'business_description': 'Substitute 5 Response Date.',
                                   'legacy_annotation': 'Substitute 5 Response Date. This indicates when substitute '
                                                        '5 responded.'},
             'PYLEVDTL.PY005FLG': {'business_description': 'Substitute 5 Agreement Flag.',
                                   'legacy_annotation': 'Substitute 5 Agreement Flag. Y/N — whether the nominated '
                                                        'substitute 4 agreed to cover.'},
             'PYLEVDTL.PYADRDES': {'business_description': 'Address During Leave.',
                                   'legacy_annotation': 'Address During Leave.'},
             'PYLEVDTL.PYAPPDTE': {'business_description': 'Date the leave application was submitted.',
                                   'legacy_annotation': 'Date the leave application was submitted.',
                                   'semantic_role': 'date',
                                   'synonyms': ['leave application date'],
                                   'temporal_role': 'event_date'},
             'PYLEVDTL.PYAPR004': {'business_description': '3rd-stage Approver.',
                                   'legacy_annotation': '3rd-stage Approver.'},
             'PYLEVDTL.PYAPR005': {'business_description': '4th-stage Approver.',
                                   'legacy_annotation': '4th-stage Approver.'},
             'PYLEVDTL.PYAPR006': {'business_description': '5th-stage Approver.',
                                   'legacy_annotation': '5th-stage Approver.'},
             'PYLEVDTL.PYAPRDBY': {'business_description': 'Final Approved By.',
                                   'legacy_annotation': 'Final Approved By. Identical population/value pattern to '
                                                        'PYVERIFY — likely the same closing step, possibly the same '
                                                        'person performing both roles, or two labels for one '
                                                        'action.'},
             'PYLEVDTL.PYAPRDT4': {'business_description': '3rd-stage Approver date.',
                                   'legacy_annotation': '3rd-stage Approver date. The date the 3rd approver approved '
                                                        'or not.'},
             'PYLEVDTL.PYAPRDT5': {'business_description': '4th stage Approver date.',
                                   'legacy_annotation': '4th stage Approver date. The date the 4th approver approved '
                                                        'or not.'},
             'PYLEVDTL.PYAPRDT6': {'business_description': '5th stage Approver date.',
                                   'legacy_annotation': '5th stage Approver date. The date the 5th approver approved '
                                                        'or not.'},
             'PYLEVDTL.PYAPRDTE': {'business_description': 'Final Approval Date.',
                                   'legacy_annotation': 'Final Approval Date.\tPaired with PYAPRDBY.'},
             'PYLEVDTL.PYAPRFL2': {'business_description': '2nd-stage Approval Decision.',
                                   'legacy_annotation': '2nd-stage Approval Decision. Y/N, paired with '
                                                        'PYDEPHED/PYSIGNDT.'},
             'PYLEVDTL.PYAPRFL4': {'business_description': '3rd-stage Approver decision (Y/N).',
                                   'legacy_annotation': '3rd-stage Approver decision (Y/N).'},
             'PYLEVDTL.PYAPRFL5': {'business_description': '4th-stage Approver decision (Y/N).',
                                   'legacy_annotation': '4th-stage Approver decision (Y/N).'},
             'PYLEVDTL.PYAPRFL6': {'business_description': '5th-stage Approver decision (Y/N).',
                                   'legacy_annotation': '5th-stage Approver decision (Y/N).'},
             'PYLEVDTL.PYAVILFL': {'business_description': 'LFA Availability/Activation Flag (Y/N).',
                                   'legacy_annotation': 'LFA Availability/Activation Flag (Y/N). Indicates whether '
                                                        'LFA is available or not.'},
             'PYLEVDTL.PYBRANCD': {'business_description': 'Branch or organizational constant stored on leave '
                                                           'applications.',
                                   'extended_annotation': 'Largely constant in supplied data; do not substitute for '
                                                          'PYDEPCDE when the question asks for division.',
                                   'legacy_annotation': 'Branch or organizational constant stored on leave '
                                                        'applications. Largely constant in supplied data; do not '
                                                        'substitute for PYDEPCDE when the question asks for '
                                                        'division.',
                                   'semantic_role': 'code',
                                   'synonyms': ['branch code']},
             'PYLEVDTL.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code. \tCompany/legal entity the leave application '
                                                        "belongs to. Usually '200' referring to ERA Infotech or "
                                                        "'100' , 201', '001', '000', '101' used for legacy "
                                                        "databases. KNOWN CORRUPT: 'RUM'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVDTL.PYDEPCDE': {'business_description': 'Applicant organizational division code in this table.',
                                   'extended_annotation': 'The physical name suggests department, but supplied '
                                                          'values use the DV division domain.',
                                   'legacy_annotation': 'Applicant organizational division code in this table. The '
                                                        'physical name suggests department, but supplied values use '
                                                        'the DV division domain.',
                                   'semantic_role': 'code',
                                   'synonyms': ['division', 'applicant division'],
                                   'value_semantics': {'code_domain': 'DV'}},
             'PYLEVDTL.PYDEPHED': {'business_description': '2nd-stage Approver (Department Head).',
                                   'legacy_annotation': '2nd-stage Approver (Department Head).'},
             'PYLEVDTL.PYDGSCDE': {'business_description': 'Designation code recorded on the leave application.',
                                   'legacy_annotation': 'Designation code recorded on the leave application.',
                                   'semantic_role': 'code',
                                   'synonyms': ['designation'],
                                   'value_semantics': {'code_domain': 'DG'}},
             'PYLEVDTL.PYDOCNAM': {'business_description': 'Attached Document Filename.',
                                   'legacy_annotation': 'Attached Document Filename. Filename\tOriginal filename of '
                                                        'the attached document (e.g. "Prescription.pdf", '
                                                        '"photo-compressed.pdf").'},
             'PYLEVDTL.PYDOCTYP': {'business_description': 'Attached Document MIME Type.',
                                   'legacy_annotation': 'Attached Document MIME Type. Populated only when a '
                                                        'supporting document (e.g. medical certificate) is '
                                                        'attached.'},
             'PYLEVDTL.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': "Employee Code. The leave applicant's employee code.",
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLEVDTL.PYENDDTE': {'business_description': 'Requested leave end date.',
                                   'legacy_annotation': 'Requested leave end date.',
                                   'semantic_role': 'date',
                                   'synonyms': ['leave to', 'leave end'],
                                   'temporal_role': 'effective_to'},
             'PYLEVDTL.PYFRGNFL': {'business_description': '"Foreign" Flag.',
                                   'legacy_annotation': '"Foreign" Flag. Likely marks leave connected to a foreign '
                                                        'posting/deputation (recalling the DS category from '
                                                        'PYCODMAS), but too sparse in this data to confirm '
                                                        'confidently.'},
             'PYLEVDTL.PYFRMDTE': {'business_description': 'Requested leave start date.',
                                   'legacy_annotation': 'Requested leave start date.',
                                   'semantic_role': 'date',
                                   'synonyms': ['leave from', 'leave start'],
                                   'temporal_role': 'effective_from'},
             'PYLEVDTL.PYLEVCDE': {'business_description': 'Leave policy or balance-bucket code used by leave '
                                                           'accounting.',
                                   'extended_annotation': 'Not interchangeable with PYLEVTYP.',
                                   'legacy_annotation': 'Leave policy or balance-bucket code used by leave '
                                                        'accounting. Not interchangeable with PYLEVTYP.',
                                   'semantic_role': 'code',
                                   'synonyms': ['leave code', 'leave balance code'],
                                   'value_semantics': {'code_domain': 'LV'}},
             'PYLEVDTL.PYLEVSTS': {'business_description': 'Leave Status.',
                                   'extended_annotation': 'Leave Status. CLO (Closed— the terminal/normal state), '
                                                          'CAN (Cancelled), RAS (exact expansion unconfirmed, but '
                                                          'functionally significant: the DPT_UPDATE_LFADTL trigger '
                                                          "specifically targets rows with PYLEVSTS='RAS' when "
                                                          'syncing LFA detail records, so this status has real '
                                                          'downstream effect, likely something like '
                                                          '"Requested/Awaiting Sanction" or a specific '
                                                          'LFA-in-process substate), APR '
                                                          '(Approved-but-not-yet-closed, — still-open applications '
                                                          'at export time that have been approved).',
                                   'legacy_annotation': 'Leave Status. CLO (Closed— the terminal/normal state), CAN '
                                                        '(Cancelled), RAS (exact expansion unconfirmed, but '
                                                        'functionally significant: the DPT_UPDATE_LFADTL trigger '
                                                        "specifically targets rows with PYLEVSTS='RAS' when syncing "
                                                        'LFA detail records, so this status has real downstream '
                                                        'effect, likely something like "Requested/Awaiting Sanction" '
                                                        'or a specific LFA-in-process substate), APR '
                                                        '(Approved-but-not-yet-closed, — still-open applications at '
                                                        'export time that have been approved).'},
             'PYLEVDTL.PYLEVTYP': {'business_description': 'Business leave type carried by the application.',
                                   'extended_annotation': 'Do not automatically decode CL/EL/SL-prefixed values '
                                                          'through similarly named PYCODMAS header domains; those '
                                                          'header collisions can represent unrelated meanings.',
                                   'legacy_annotation': 'Business leave type carried by the application. Do not '
                                                        'automatically decode CL/EL/SL-prefixed values through '
                                                        'similarly named PYCODMAS header domains; those header '
                                                        'collisions can represent unrelated meanings.',
                                   'semantic_role': 'code',
                                   'synonyms': ['leave type']},
             'PYLEVDTL.PYLFAFLG': {'business_description': 'Leave Fare Assistance Flag (Y/N).',
                                   'legacy_annotation': 'Leave Fare Assistance Flag (Y/N). Whether this leave is a '
                                                        'leave fare assistance leave (i.e., paid/earned leave).'},
             'PYLEVDTL.PYLFAPAY': {'business_description': 'LFA Payment Flag.',
                                   'legacy_annotation': 'LFA Payment Flag. Marks whether the LFA cash benefit (not '
                                                        'just the leave) was disbursed.'},
             'PYLEVDTL.PYMEDDOC': {'business_description': 'BLOB of the attached medical document (e.g.',
                                   'legacy_annotation': 'BLOB of the attached medical document (e.g. medical '
                                                        'certificate scan).'},
             'PYLEVDTL.PYPURPOS': {'business_description': 'Leave Purpose/Reason in free text explaining the purpose '
                                                           'behind the leave.',
                                   'legacy_annotation': 'Leave Purpose/Reason in free text explaining the purpose '
                                                        'behind the leave.'},
             'PYLEVDTL.PYREMRKS': {'business_description': 'HR Remarks.',
                                   'legacy_annotation': 'HR Remarks. Free text.'},
             'PYLEVDTL.PYSBSNDT': {'business_description': '1st-stage Approver Response Date.',
                                   'legacy_annotation': '1st-stage Approver Response Date.'},
             'PYLEVDTL.PYSIGNDT': {'business_description': '2nd-stage Approver Response Date.',
                                   'legacy_annotation': '2nd-stage Approver Response Date.'},
             'PYLEVDTL.PYSUB001': {'business_description': 'Substitute/Replacement Employee 1 for leave applicant.',
                                   'legacy_annotation': 'Substitute/Replacement Employee 1 for leave applicant. It '
                                                        'is the first employee nominated to cover duties.'},
             'PYLEVDTL.PYSUB002': {'business_description': 'Substitute/Replacement Employee 2 for leave applicant.',
                                   'legacy_annotation': 'Substitute/Replacement Employee 2 for leave applicant. It '
                                                        'is the second employee nominated to cover duties.'},
             'PYLEVDTL.PYSUB003': {'business_description': 'Substitute/Replacement Employee 3 for leave applicant.',
                                   'legacy_annotation': 'Substitute/Replacement Employee 3 for leave applicant. It '
                                                        'is the third employee nominated to cover duties.'},
             'PYLEVDTL.PYSUB004': {'business_description': 'Substitute/Replacement Employee 4 for leave applicant.',
                                   'legacy_annotation': 'Substitute/Replacement Employee 4 for leave applicant. It '
                                                        'is the fourth employee nominated to cover duties.'},
             'PYLEVDTL.PYSUB005': {'business_description': 'Substitute/Replacement Employee 5 for leave applicant.',
                                   'legacy_annotation': 'Substitute/Replacement Employee 5 for leave applicant. It '
                                                        'is the fourth employee nominated to cover duties.'},
             'PYLEVDTL.PYSUBFLG': {'business_description': '1st-stage Approval Decision (Y/N)',
                                   'legacy_annotation': '1st-stage Approval Decision (Y/N)'},
             'PYLEVDTL.PYSUBHED': {'business_description': '1st-stage Approver (Section/Unit Head).',
                                   'legacy_annotation': '1st-stage Approver (Section/Unit Head).'},
             'PYLEVDTL.PYTELMOB': {'business_description': 'Contact Mobile Number.',
                                   'legacy_annotation': 'Contact Mobile Number.'},
             'PYLEVDTL.PYVERDTE': {'business_description': 'Final Verification Date.',
                                   'legacy_annotation': 'Final Verification Date. Paired with PYVERIFY.'},
             'PYLEVDTL.PYVERIFY': {'business_description': 'Final Verification — Verified By.',
                                   'legacy_annotation': 'Final Verification — Verified By. HR-side closing '
                                                        'verification, distinct from the department approval '
                                                        'cascade'},
             'PYLEVDTL.TIMSTAMP': {'business_description': 'Row creation/last-touch timestamp.',
                                   'legacy_annotation': 'Row creation/last-touch timestamp.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVMST.ATTLEVDD': {'business_description': 'Attendance-linked Leave Days.',
                                   'legacy_annotation': 'Attendance-linked Leave Days.'},
             'PYLEVMST.PYACRDTE': {'business_description': 'Accrual Date.',
                                   'legacy_annotation': 'Accrual Date. Date the balance was last accrued/updated.'},
             'PYLEVMST.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. Constant '200' referring to ERA Infotech Ltd "
                                                        "plus legacy '100' rows also referring to ERA Infotech Ltd.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVMST.PYELGEND': {'business_description': 'End of the employee leave-eligibility period.',
                                   'legacy_annotation': 'End of the employee leave-eligibility period.',
                                   'semantic_role': 'date',
                                   'synonyms': ['leave eligibility end'],
                                   'temporal_role': 'effective_to'},
             'PYLEVMST.PYELGSTR': {'business_description': 'Start of the employee leave-eligibility period.',
                                   'legacy_annotation': 'Start of the employee leave-eligibility period.',
                                   'semantic_role': 'date',
                                   'synonyms': ['leave eligibility start'],
                                   'temporal_role': 'effective_from'},
             'PYLEVMST.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLEVMST.PYFPSELG': {'business_description': 'Foreign Passage Eligibility.',
                                   'legacy_annotation': 'Foreign Passage Eligibility. Usually null.'},
             'PYLEVMST.PYLEVAVL': {'business_description': 'Leave already availed or used, not the currently '
                                                           'available balance.',
                                   'extended_annotation': 'Leave Availed (days taken). Despite the "AVL" suggesting '
                                                          '"available," the trigger evidence points to this being '
                                                          'days already taken/used, synced from PYLEVBAL.PYADVAVL '
                                                          '("Advance Leave Availed"). Wide range including negatives '
                                                          '(−72 to 366) — the extreme values look like '
                                                          "historical/migrated data rather than a single year's "
                                                          'usage; The available balance is `PYYRLBAL`.',
                                   'legacy_annotation': 'Leave already availed or used, not the currently available '
                                                        'balance.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['leave used', 'leave taken'],
                                   'unit': 'days'},
             'PYLEVMST.PYLEVCDE': {'business_description': 'Leave code whose current balance is stored.',
                                   'extended_annotation': 'Leave Code. LV001 (Earned), LV013 (Casual), LV003 (Sick), '
                                                          'LV006 , LV002 , LV014/LV005 — same PYCODMAS-referencing '
                                                          'leave-bucket codes. JOIN PATTERN — value is a '
                                                          'concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'Leave code whose current balance is stored.',
                                   'semantic_role': 'code',
                                   'synonyms': ['leave type', 'leave code'],
                                   'value_semantics': {'code_domain': 'LV'}},
             'PYLEVMST.PYLEVENC': {'business_description': 'Leave amount currently eligible for encashment.',
                                   'legacy_annotation': 'Leave amount currently eligible for encashment.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['encashable leave', 'leave encashment balance'],
                                   'unit': 'days'},
             'PYLEVMST.PYOSTAMP': {'business_description': 'Last operator stamp of who updated this record.',
                                   'legacy_annotation': 'Last operator stamp of who updated this record. Codes '
                                                        "usually include 'system', 'SYSTEM', etc.",
                                   'semantic_role': 'audit'},
             'PYLEVMST.PYRSVBAL': {'business_description': 'Reserved/Excess Leave Balance.',
                                   'legacy_annotation': 'Reserved/Excess Leave Balance. An overflow-cap mechanism '
                                                        'that rarely triggers.'},
             'PYLEVMST.PYTSTAMP': {'business_description': 'Last timestamp when the record was updated.',
                                   'legacy_annotation': 'Last timestamp when the record was updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVMST.PYYRLBAL': {'business_description': 'Current available yearly leave balance for this employee '
                                                           'and leave code.',
                                   'extended_annotation': 'Yearly Leave Balance. Current available balance for the '
                                                          'year. Written directly by the PYLEVBAL trigger (PYCURBAL '
                                                          '− PYADVAVL). Range −5 to 415 — the negative values '
                                                          "represent employees who've taken more leave than "
                                                          'currently accrued (an overdraft, consistent with '
                                                          'advance-leave-usage patterns already seen in PYLEVBAL).',
                                   'legacy_annotation': 'Current available yearly leave balance for this employee '
                                                        'and leave code.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['current leave balance', 'remaining leave', 'available leave'],
                                   'unit': 'days'},
             'PYLEVPRO.OPRSTAMP': {'business_description': 'Processing User / Operator.',
                                   'legacy_annotation': 'Processing User / Operator. Identifier of the user, system '
                                                        'account, or process that performed the leave-balance '
                                                        'calculation/update.',
                                   'semantic_role': 'audit'},
             'PYLEVPRO.PYCALDTE': {'business_description': 'Leave Balance Calculation Date.',
                                   'legacy_annotation': 'Leave Balance Calculation Date. Effective calculation date '
                                                        'or cut-off date for the leave-balance calculation. Used to '
                                                        "identify when the employee's balance for the leave year was "
                                                        'calculated.'},
             'PYLEVPRO.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code. Identifies the company/legal entity to which '
                                                        'the employee leave-balance calculation belongs.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVPRO.PYCURBAL': {'business_description': 'Calculated Current Leave Balance.',
                                   'legacy_annotation': 'Calculated Current Leave Balance. Resulting leave balance '
                                                        'after applying the opening balance, yearly entitlement and '
                                                        'applicable leave-balance rules such as limits or caps. This '
                                                        'is the calculated balance used to update the operational '
                                                        'leave master.'},
             'PYLEVPRO.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code. Identifies the employee whose leave balance '
                                                        'is being calculated.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLEVPRO.PYJOCODE': {'business_description': 'Job Confirmation / Leave Eligibility Date.',
                                   'extended_annotation': 'Job Confirmation / Leave Eligibility Date. Probable '
                                                          'employment confirmation or eligibility-related date used '
                                                          'when calculating leave entitlement for newer employees. '
                                                          'It is stored as a DATE and is often later than the '
                                                          'joining date. Exact business terminology should be '
                                                          'confirmed from PYEMPMAS.',
                                   'legacy_annotation': 'Job Confirmation / Leave Eligibility Date. Probable '
                                                        'employment confirmation or eligibility-related date used '
                                                        'when calculating leave entitlement for newer employees. It '
                                                        'is stored as a DATE and is often later than the joining '
                                                        'date. Exact business terminology should be confirmed from '
                                                        'PYEMPMAS.'},
             'PYLEVPRO.PYJOINDT': {'business_description': 'Employee Joining Date.',
                                   'legacy_annotation': "Employee Joining Date. Employee's joining date captured "
                                                        'when the balance calculation depends on employment tenure '
                                                        "or a newly joined employee's entitlement. Mostly null in "
                                                        'historical annual calculations but populated in newer '
                                                        'employee-specific accrual records.'},
             'PYLEVPRO.PYLEVCDE': {'business_description': 'Leave Code.',
                                   'extended_annotation': 'Leave Code. Identifies the leave entitlement/balance '
                                                          "category for which the employee's balance is calculated, "
                                                          'such as LV001, LV003, or LV013. JOIN PATTERN — value is a '
                                                          'concatenation of two PYCODMAS columns. MUST join as: '
                                                          '`JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                          '<alias>.<COLUMN>`',
                                   'legacy_annotation': 'Leave Code. Identifies the leave entitlement/balance '
                                                        "category for which the employee's balance is calculated, "
                                                        'such as LV001, LV003, or LV013. JOIN PATTERN — value is a '
                                                        'concatenation of two PYCODMAS columns. MUST join as: `JOIN '
                                                        'PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE ` = '
                                                        '<alias>.<COLUMN>`'},
             'PYLEVPRO.PYLEVYER': {'business_description': 'Leave Year.',
                                   'legacy_annotation': 'Leave Year. Year to which the leave balance calculation or '
                                                        'entitlement allocation relates. It is the leave/accrual '
                                                        'year and does not necessarily equal the calendar year in '
                                                        'which the record was processed.'},
             'PYLEVPRO.PYOPNBAL': {'business_description': 'Opening Leave Balance.',
                                   'extended_annotation': 'Opening Leave Balance. Leave balance brought into the '
                                                          "calculation before the current year's entitlement/accrual "
                                                          'is applied. Typically represents prior available or '
                                                          'carried-forward leave and can be negative where prior '
                                                          'leave usage exceeded the available balance.',
                                   'legacy_annotation': 'Opening Leave Balance. Leave balance brought into the '
                                                        "calculation before the current year's entitlement/accrual "
                                                        'is applied. Typically represents prior available or '
                                                        'carried-forward leave and can be negative where prior leave '
                                                        'usage exceeded the available balance.'},
             'PYLEVPRO.PYPRCDTE': {'business_description': 'Leave Balance Processing Date.',
                                   'legacy_annotation': 'Leave Balance Processing Date. Date associated with '
                                                        'processing the leave-balance calculation. Usually close to '
                                                        'PYCALDTE and represents the processing date for the '
                                                        'accrual/balance operation.'},
             'PYLEVPRO.PYRSVBAL': {'business_description': 'Reserved / Excess Leave Balance.',
                                   'legacy_annotation': 'Reserved / Excess Leave Balance. Portion of the calculated '
                                                        'leave balance held separately as reserved balance, '
                                                        'typically when the combined opening and yearly balance '
                                                        'exceeds the allowed current-balance limit.'},
             'PYLEVPRO.PYUPDFLG': {'business_description': 'Leave Master Update Flag.',
                                   'legacy_annotation': 'Leave Master Update Flag. Indicates whether this calculated '
                                                        'balance should update the operational employee leave '
                                                        'master. The trigger runs only when this flag is Y.'},
             'PYLEVPRO.PYYERBAL': {'business_description': 'Yearly Leave Entitlement / Accrual.',
                                   'legacy_annotation': 'Yearly Leave Entitlement / Accrual. Number of leave days '
                                                        'allocated or accrued for the employee for the specified '
                                                        'leave code and leave year according to applicable employee '
                                                        'leave rules.'},
             'PYLEVPRO.TIMSTAMP': {'business_description': 'Processing Timestamp.',
                                   'legacy_annotation': 'Processing Timestamp. Audit timestamp showing when the '
                                                        'balance calculation record was created or processed.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVSTD.PYASNCOD': {'business_description': 'Assigned Approver Tier Code.',
                                   'legacy_annotation': 'Assigned Approver Tier Code. The HT-code responsible for '
                                                        'this stage.'},
             'PYLEVSTD.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. Constant '200'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVSTD.PYDOCNUM': {'business_description': 'Policy Document Number.',
                                   'legacy_annotation': 'Policy Document Number.'},
             'PYLEVSTD.PYEFFDTE': {'business_description': 'Effective Date.', 'legacy_annotation': 'Effective Date.'},
             'PYLEVSTD.PYEXPDTE': {'business_description': 'Expiry Date.', 'legacy_annotation': 'Expiry Date.'},
             'PYLEVSTD.PYLEVCAT': {'business_description': 'Leave Category.', 'legacy_annotation': 'Leave Category.'},
             'PYLEVSTD.PYOSTAMP': {'business_description': 'Operator Stamp regarding who last updated the record.',
                                   'legacy_annotation': 'Operator Stamp regarding who last updated the record.',
                                   'semantic_role': 'audit'},
             'PYLEVSTD.PYSRLNUM': {'business_description': 'Approval Stage Sequence Number.',
                                   'legacy_annotation': 'Approval Stage Sequence Number. 1, 2, 3, or 4 — the '
                                                        'position of this tier in the approval chain for the '
                                                        'document.'},
             'PYLEVSTD.PYTSTAMP': {'business_description': 'Timestamp of when the last update to this column '
                                                           'occurred.',
                                   'legacy_annotation': 'Timestamp of when the last update to this column occurred.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLEVSTP.PYBRNTYP': {'business_description': 'Branch Type.',
                                   'legacy_annotation': "Branch Type. Constant 'O' across all rows — likely "
                                                        '"Office" as opposed to some other branch/location type not '
                                                        'present in this data.'},
             'PYLEVSTP.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. \tConstant '200'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLEVSTP.PYDOCNUM': {'business_description': 'Policy Document Number.',
                                   'legacy_annotation': 'Policy Document Number. Unique per policy — joins to '
                                                        'PYLEVSTD.PYDOCNUM.'},
             'PYLEVSTP.PYEFFDTE': {'business_description': 'Policy Effective Date.',
                                   'legacy_annotation': 'Policy Effective Date. When this policy version takes '
                                                        'effect.'},
             'PYLEVSTP.PYEMPGRP': {'business_description': 'Employee Tier/Group Code.',
                                   'legacy_annotation': 'Employee Tier/Group Code. The tier this specific policy row '
                                                        'targets (HT001–HT009).'},
             'PYLEVSTP.PYEXPDTE': {'business_description': 'Policy Expiry Date.',
                                   'legacy_annotation': 'Policy Expiry Date. When this policy version expires.'},
             'PYLEVSTP.PYLEVCAT': {'business_description': 'Leave Category.',
                                   'legacy_annotation': 'Leave Category. Full leave-type code (CL001, EL001, MT001, '
                                                        'PL001, BL001, QL001, SL001) — same vocabulary as PYLEVTYP '
                                                        'elsewhere.'},
             'PYLEVSTP.PYLFAFLG': {'business_description': 'LFA-linked Policy Flag.',
                                   'legacy_annotation': 'LFA-linked Policy Flag. Whether the policy is related to '
                                                        'LFA.'},
             'PYLEVSTP.PYNOOFAP': {'business_description': 'Number of Approvals Required.',
                                   'legacy_annotation': 'Number of Approvals Required. The declared approval-chain '
                                                        'length for this policy.'},
             'PYLEVSTP.PYNOOFDY': {'business_description': 'Number of Days.', 'legacy_annotation': 'Number of Days.'},
             'PYLEVSTP.PYOSTAMP': {'business_description': 'Operator Stamp of who last updated this row/policy.',
                                   'legacy_annotation': 'Operator Stamp of who last updated this row/policy.',
                                   'semantic_role': 'audit'},
             'PYLEVSTP.PYPOLICY': {'business_description': 'Leave Type Abbreviation.',
                                   'legacy_annotation': 'Leave Type Abbreviation. 2-letter short code (CL, EL, MT, '
                                                        'PL, BL, QL, SP) — the un-suffixed version of PYLEVCAT.'},
             'PYLEVSTP.PYSCHFLG': {'business_description': 'Policy Scheme Type.',
                                   'legacy_annotation': "Policy Scheme Type. 'T' (Tenure-based, tiers HT001–HT004) "
                                                        "or 'G' (Grade-based, tiers HT006,HT007,HT009)"},
             'PYLEVSTP.PYTSTAMP': {'business_description': 'Timestamp of when this row/policy was last updated.',
                                   'legacy_annotation': 'Timestamp of when this row/policy was last updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLFADTL.OPRSTAMP': {'business_description': 'Operator Stamp.',
                                   'legacy_annotation': 'Operator Stamp. Who made the last changes.',
                                   'semantic_role': 'audit'},
             'PYLFADTL.PYACTAMT': {'business_description': 'Actual component amount.',
                                   'legacy_annotation': 'Actual component amount.'},
             'PYLFADTL.PYAPPDTE': {'business_description': 'LFA Application date.',
                                   'legacy_annotation': 'LFA Application date. This is the entry date in the system '
                                                        'the employee applies for the LFA. This is NOT the same as '
                                                        'the LFA start date.'},
             'PYLFADTL.PYAPRDBY': {'business_description': 'Approver Employee code.',
                                   'legacy_annotation': 'Approver Employee code.'},
             'PYLFADTL.PYAPRDTE': {'business_description': 'Approval Date.',
                                   'legacy_annotation': 'Approval Date. The date the application was approved.'},
             'PYLFADTL.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. Usually '200' for employees.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLFADTL.PYEMPCDE': {'business_description': 'Employee Code → PYEMPMAS.',
                                   'legacy_annotation': 'Employee Code → PYEMPMAS.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLFADTL.PYENDDTE': {'business_description': 'The date the requested LFA (leave) ends at.',
                                   'legacy_annotation': 'The date the requested LFA (leave) ends at.'},
             'PYLFADTL.PYERNCDE': {'business_description': 'The specific pay-structure component this LFA line '
                                                           "applies to, ER-prefixed → PYCODMAS, matching PYCMPDEF's "
                                                           "component set for the employee's designation.",
                                   'legacy_annotation': 'The specific pay-structure component this LFA line applies '
                                                        "to, ER-prefixed → PYCODMAS, matching PYCMPDEF's component "
                                                        "set for the employee's designation."},
             'PYLFADTL.PYFINAMT': {'business_description': 'Final/approved component amount.',
                                   'legacy_annotation': 'Final/approved component amount.'},
             'PYLFADTL.PYFRMDTE': {'business_description': 'The date the requested LFA (leave) starts from.',
                                   'legacy_annotation': 'The date the requested LFA (leave) starts from.'},
             'PYLFADTL.PYLEVCDE': {'business_description': 'Internal leave bucket, LV001 → PYCODMAS.',
                                   'legacy_annotation': 'Internal leave bucket, LV001 → PYCODMAS.'},
             'PYLFADTL.PYLEVSTS': {'business_description': 'Status of the application — CLO (Closed— the '
                                                           'terminal/normal state), CAN (Cancelled), RAS (exact '
                                                           'expansion unconfirmed, but functionally significant: the '
                                                           'DPT_UPDATE_LFADTL trigger specifically targets rows with '
                                                           "PYLEVSTS='RAS' when...",
                                   'extended_annotation': 'Status of the application — CLO (Closed— the '
                                                          'terminal/normal state), CAN (Cancelled), RAS (exact '
                                                          'expansion unconfirmed, but functionally significant: the '
                                                          'DPT_UPDATE_LFADTL trigger specifically targets rows with '
                                                          "PYLEVSTS='RAS' when syncing LFA detail records, so this "
                                                          'status has real downstream effect, likely something like '
                                                          '"Requested/Awaiting Sanction" or a specific '
                                                          'LFA-in-process substate), APR '
                                                          '(Approved-but-not-yet-closed, — still-open applications '
                                                          'at export time that have been approved).',
                                   'legacy_annotation': 'Status of the application — CLO (Closed— the '
                                                        'terminal/normal state), CAN (Cancelled), RAS (exact '
                                                        'expansion unconfirmed, but functionally significant: the '
                                                        'DPT_UPDATE_LFADTL trigger specifically targets rows with '
                                                        "PYLEVSTS='RAS' when syncing LFA detail records, so this "
                                                        'status has real downstream effect, likely something like '
                                                        '"Requested/Awaiting Sanction" or a specific LFA-in-process '
                                                        'substate), APR (Approved-but-not-yet-closed, — still-open '
                                                        'applications at export time that have been approved).'},
             'PYLFADTL.PYLEVTYP': {'business_description': "Earning component code, Constant 'EL001' — LFA is "
                                                           'exclusively an Earned Leave benefit.',
                                   'legacy_annotation': "Earning component code, Constant 'EL001' — LFA is "
                                                        'exclusively an Earned Leave benefit. References →  '
                                                        'PYCMPDEF.PYERNCDE.'},
             'PYLFADTL.PYPERCEN': {'business_description': 'Percentage of the component applied — 100 (69%) or 50 '
                                                           '(31%, partial eligibility).',
                                   'legacy_annotation': 'Percentage of the component applied — 100 (69%) or 50 (31%, '
                                                        'partial eligibility).'},
             'PYLFADTL.SWAPCOL': {},
             'PYLFADTL.TIMSTAMP': {'business_description': 'Operator timestamp.',
                                   'legacy_annotation': 'Operator timestamp. When the last changes were made.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLFADUE.OPRSTAMP': {'business_description': 'Operator timestamp of who last updated the application.',
                                   'legacy_annotation': 'Operator timestamp of who last updated the application.',
                                   'semantic_role': 'audit'},
             'PYLFADUE.PYAVLFLG': {'business_description': 'Availability flag — Y (yes) or null if not available.',
                                   'legacy_annotation': 'Availability flag — Y (yes) or null if not available.'},
             'PYLFADUE.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. '200' for ERA Infotech Ltd, '100' for legacy "
                                                        'values. Error otherwise.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLFADUE.PYDUEDTE': {'business_description': 'The date this LFA cycle becomes due.',
                                   'legacy_annotation': 'The date this LFA cycle becomes due.'},
             'PYLFADUE.PYDUEEND': {'business_description': 'The end date of the LFA eligibility.',
                                   'legacy_annotation': 'The end date of the LFA eligibility.'},
             'PYLFADUE.PYDUEFRM': {'business_description': 'The start date of the LFA eligibility.',
                                   'legacy_annotation': 'The start date of the LFA eligibility.'},
             'PYLFADUE.PYEMPCDE': {'business_description': 'Employee code → PYEMPMAS.',
                                   'legacy_annotation': 'Employee code → PYEMPMAS.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLFADUE.PYENDDTE': {'business_description': 'The end date of the LFA leave taken against this LFA '
                                                           'cycle once availed.',
                                   'legacy_annotation': 'The end date of the LFA leave taken against this LFA cycle '
                                                        'once availed. Can be null when the LFA is due '
                                                        'due-but-not-yet-taken cycles.'},
             'PYLFADUE.PYFRMDTE': {'business_description': 'The start date of the LFA leave taken against this LFA '
                                                           'cycle once availed.',
                                   'legacy_annotation': 'The start date of the LFA leave taken against this LFA '
                                                        'cycle once availed. Can be null when the LFA is due '
                                                        'due-but-not-yet-taken cycles.'},
             'PYLFADUE.PYJOCODE': {'business_description': 'Employee confirmation-adjacent date.',
                                   'legacy_annotation': 'Employee confirmation-adjacent date.'},
             'PYLFADUE.PYJOINDT': {'business_description': 'Employee join date.',
                                   'legacy_annotation': 'Employee join date.'},
             'PYLFADUE.PYLEVEDT': {},
             'PYLFADUE.PYLEVSDT': {},
             'PYLFADUE.PYLFAAMT': {'business_description': 'LFA cash amount.',
                                   'legacy_annotation': 'LFA cash amount. This column is structurally present but '
                                                        'the real amount lives in the detail table.'},
             'PYLFADUE.TAKETIME': {'business_description': 'A cycle-occurrence counter — dominant value 2 , 1 — '
                                                           'possibly which LFA cycle number this is for the employee '
                                                           '(1st, 2nd...), consistent with LFA commonly being a '
                                                           'biennial (every-2-year) benefit in this region.',
                                   'legacy_annotation': 'A cycle-occurrence counter — dominant value 2 , 1 — '
                                                        'possibly which LFA cycle number this is for the employee '
                                                        '(1st, 2nd...), consistent with LFA commonly being a '
                                                        'biennial (every-2-year) benefit in this region.'},
             'PYLFADUE.TIMSTAMP': {'business_description': 'Timestamp of when the last update to the application was '
                                                           'done.',
                                   'legacy_annotation': 'Timestamp of when the last update to the application was '
                                                        'done.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLFAMPR.APLBEFOR': {'business_description': 'Required application lead time before LFA or leave '
                                                           'begins.',
                                   'legacy_annotation': 'Required application lead time before LFA or leave begins.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['application lead time'],
                                   'unit': 'days'},
             'PYLFAMPR.LEVTAKFL': {'business_description': 'Leave-taken requirement or control flag in the LFA '
                                                           'policy.',
                                   'legacy_annotation': 'Leave-taken requirement or control flag in the LFA policy.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['leave taken flag']},
             'PYLFAMPR.MAXLFADY': {'business_description': 'Maximum qualifying or allowed LFA leave days.',
                                   'legacy_annotation': 'Maximum qualifying or allowed LFA leave days.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['maximum LFA days'],
                                   'unit': 'days'},
             'PYLFAMPR.MINLFADY': {'business_description': 'Minimum qualifying LFA leave days.',
                                   'legacy_annotation': 'Minimum qualifying LFA leave days.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['minimum LFA days'],
                                   'unit': 'days'},
             'PYLFAMPR.NOOFAPPL': {'business_description': 'Number of LFA applications or uses configured by policy.',
                                   'legacy_annotation': 'Number of LFA applications or uses configured by policy.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['LFA applications'],
                                   'unit': 'count'},
             'PYLFAMPR.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLFAMPR.PYERNCDE': {'business_description': 'Payroll earning component used for Leave Fare '
                                                           'Assistance.',
                                   'legacy_annotation': 'Payroll earning component used for Leave Fare Assistance.',
                                   'semantic_role': 'code',
                                   'synonyms': ['LFA earning component']},
             'PYLFAMPR.PYOSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYLFAMPR.PYTSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLFAMPR.REMARKS': {},
             'PYLFAMPR.WORKDYFG': {'business_description': 'Working-day treatment flag in the LFA policy.',
                                   'legacy_annotation': 'Working-day treatment flag in the LFA policy.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['working day flag']},
             'PYLONADV.CLREASON': {'business_description': 'Closure reason.',
                                   'legacy_annotation': 'Closure reason. Free text, includes real narrative detail '
                                                        'on loan adjustments.'},
             'PYLONADV.PYACCTCD': {'business_description': 'GL account code the loan is booked under.',
                                   'legacy_annotation': 'GL account code the loan is booked under.'},
             'PYLONADV.PYACTYPE': {'business_description': 'Loan account type, L-prefixed (L08, L05, L04...) — '
                                                           'tracks PYADVCDE/PYERDDCD proportions almost exactly, a '
                                                           'third parallel encoding of the same loan-type dimension.',
                                   'legacy_annotation': 'Loan account type, L-prefixed (L08, L05, L04...) — tracks '
                                                        'PYADVCDE/PYERDDCD proportions almost exactly, a third '
                                                        'parallel encoding of the same loan-type dimension.'},
             'PYLONADV.PYADVCDE': {'business_description': 'Advance/loan type code, AD-prefixed → PYCODMAS '
                                                           "PYHDRCDE='AD'.",
                                   'legacy_annotation': 'Advance/loan type code, AD-prefixed → PYCODMAS '
                                                        "PYHDRCDE='AD'.  (e.g.,  AD004 , AD005)."},
             'PYLONADV.PYCOMCDE': {'business_description': "Company code — '200' for ERA Infotech Ltd, plus "
                                                           "legacy/rare codes '100','101','001','002','500'",
                                   'legacy_annotation': "Company code — '200' for ERA Infotech Ltd, plus legacy/rare "
                                                        "codes '100','101','001','002','500'",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYLONADV.PYCOSTCD': {'business_description': 'Cost center.',
                                   'legacy_annotation': "Cost center. Constant '201'"},
             'PYLONADV.PYCURCDE': {'business_description': 'Currency (e.g., BDT).',
                                   'legacy_annotation': 'Currency (e.g., BDT).'},
             'PYLONADV.PYDOCDTE': {'business_description': 'Date the document was raised.',
                                   'legacy_annotation': 'Date the document was raised.'},
             'PYLONADV.PYDOCNUM': {'business_description': 'Document number — the specific HR-action document '
                                                           'reference.',
                                   'legacy_annotation': 'Document number — the specific HR-action document '
                                                        'reference. Part of the primary key alongside doc '
                                                        'type/subtype/dates.'},
             'PYLONADV.PYDOCTYP': {'business_description': "Constant 'AD' (Advance) — a dedicated document-type "
                                                           "series, distinct from PYGRWHDR's type codes.",
                                   'legacy_annotation': "Constant 'AD' (Advance) — a dedicated document-type series, "
                                                        "distinct from PYGRWHDR's type codes."},
             'PYLONADV.PYEMPCDE': {'business_description': 'Employee code → PYEMPMAS.',
                                   'legacy_annotation': 'Employee code → PYEMPMAS.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYLONADV.PYERDDCD': {'business_description': 'The deduction code used to recover installments from '
                                                           'salary, DD-prefixed → PYCODMAS.',
                                   'legacy_annotation': 'The deduction code used to recover installments from '
                                                        'salary, DD-prefixed → PYCODMAS. Tightly paired with '
                                                        'PYADVCDE (AD004↔DD008, AD005↔DD050) — same proportions, '
                                                        'confirming a fixed 1:1 loan-type-to-deduction-code '
                                                        'mapping.'},
             'PYLONADV.PYGRCPRD': {'business_description': 'Grace period, likely in months — mostly 0, rare values '
                                                           'up to 18.',
                                   'legacy_annotation': 'Grace period, likely in months — mostly 0, rare values up '
                                                        'to 18.'},
             'PYLONADV.PYINAMNT': {'business_description': 'Installment amount.',
                                   'legacy_annotation': 'Installment amount.'},
             'PYLONADV.PYINFAMT': {'business_description': 'Final installment amount.',
                                   'legacy_annotation': 'Final installment amount.'},
             'PYLONADV.PYLENDER': {'business_description': 'Constant \'201\' (99%) — likely representing "the '
                                                           'company itself is the lender" via the same recycled '
                                                           'department-style constant used everywhere else in this '
                                                           'schema, rather than a genuine external-lender code.',
                                   'extended_annotation': 'Constant \'201\' (99%) — likely representing "the company '
                                                          'itself is the lender" via the same recycled '
                                                          'department-style constant used everywhere else in this '
                                                          'schema, rather than a genuine external-lender code. Small '
                                                          "rare alternates ('003','007','028','00000') unexplained.",
                                   'legacy_annotation': 'Constant \'201\' (99%) — likely representing "the company '
                                                        'itself is the lender" via the same recycled '
                                                        'department-style constant used everywhere else in this '
                                                        'schema, rather than a genuine external-lender code. Small '
                                                        "rare alternates ('003','007','028','00000') unexplained."},
             'PYLONADV.PYLNAMNT': {'business_description': 'Original loan amount.',
                                   'legacy_annotation': 'Original loan amount.'},
             'PYLONADV.PYLNFAMT': {'business_description': 'Final/approved loan amount.',
                                   'legacy_annotation': 'Final/approved loan amount.'},
             'PYLONADV.PYLONREF': {'business_description': 'Loan reference number — mostly system-generated '
                                                           "alphanumeric, but at least one value ('20139FAHMIA') "
                                                           'contains a human name fragment, suggesting some '
                                                           'references were manually typed rather than '
                                                           'system-assigned.',
                                   'legacy_annotation': 'Loan reference number — mostly system-generated '
                                                        "alphanumeric, but at least one value ('20139FAHMIA') "
                                                        'contains a human name fragment, suggesting some references '
                                                        'were manually typed rather than system-assigned.'},
             'PYLONADV.PYLONWAV': {'business_description': 'Loan waiver count/flag.',
                                   'legacy_annotation': 'Loan waiver count/flag. Rare, likely '
                                                        'resignation/death-related forgiveness.'},
             'PYLONADV.PYLSTINS': {'business_description': 'Last installment amount.',
                                   'legacy_annotation': 'Last installment amount. Can include negative values (min '
                                                        '−6,516), likely representing a credit/overpayment '
                                                        'adjustment rather than a normal installment.'},
             'PYLONADV.PYLSTREC': {'business_description': 'Date of last installment received.',
                                   'legacy_annotation': 'Date of last installment received.'},
             'PYLONADV.PYNOINST': {'business_description': 'Number of installments.',
                                   'legacy_annotation': 'Number of installments.'},
             'PYLONADV.PYOSTAMP': {'business_description': 'Operator Stamp on who last updated this row by employee '
                                                           'ID.',
                                   'legacy_annotation': 'Operator Stamp on who last updated this row by employee ID.',
                                   'semantic_role': 'audit'},
             'PYLONADV.PYPDAMNT': {'business_description': 'Amount paid to date.',
                                   'legacy_annotation': 'Amount paid to date.'},
             'PYLONADV.PYPDFAMT': {},
             'PYLONADV.PYPDINST': {'business_description': 'Number of installments paid so far.',
                                   'legacy_annotation': 'Number of installments paid so far.'},
             'PYLONADV.PYPDMAMT': {'business_description': 'Amount paid this month.',
                                   'legacy_annotation': 'Amount paid this month.'},
             'PYLONADV.PYPRFLAG': {'business_description': "Processed flag — 'Y', small'N'/'C' minority.",
                                   'legacy_annotation': "Processed flag — 'Y', small'N'/'C' minority."},
             'PYLONADV.PYPRNAMT': {'business_description': 'Principal amount.',
                                   'legacy_annotation': 'Principal amount.'},
             'PYLONADV.PYSTRDTE': {'business_description': 'Loan repayment period start date.',
                                   'legacy_annotation': 'Loan repayment period start date.'},
             'PYLONADV.PYSUBTYP': {'business_description': 'Document identifier.',
                                   'legacy_annotation': 'Document identifier. 1 = effective/applied record '
                                                        '(propagates to PYEMPMAS/PYLFADUE via trigger); 2 = '
                                                        'draft/reversed/not applied.'},
             'PYLONADV.PYTODATE': {'business_description': 'Loan repayment period end date.',
                                   'legacy_annotation': 'Loan repayment period end date.'},
             'PYLONADV.PYTOTWIV': {'business_description': 'Total waived amount.',
                                   'legacy_annotation': 'Total waived amount. Usually null.'},
             'PYLONADV.PYTSTAMP': {'business_description': 'Timestamp on when this row was last updated.',
                                   'legacy_annotation': 'Timestamp on when this row was last updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYLONADV.PYWIVAMT': {'business_description': 'Total waiver amount.',
                                   'legacy_annotation': 'Total waiver amount. Usually null.'},
             'PYLONADV.PYWIVFLG': {},
             'PYMOVDTL.OPRSTAMP': {'business_description': 'Operator Stamp employee code of the person who last '
                                                           'updated the application.',
                                   'legacy_annotation': 'Operator Stamp employee code of the person who last updated '
                                                        'the application.',
                                   'semantic_role': 'audit'},
             'PYMOVDTL.PYAPPDTE': {'business_description': 'The Date of the movement.',
                                   'legacy_annotation': 'The\tDate of the movement.'},
             'PYMOVDTL.PYAPRDTE': {'business_description': 'The date of approval of the movement application.',
                                   'legacy_annotation': 'The date of approval of the movement application.'},
             'PYMOVDTL.PYAPRFLG': {'business_description': "Approval flag — 'Y' for yes, 'N' for no.",
                                   'legacy_annotation': "Approval flag — 'Y' for yes, 'N' for no."},
             'PYMOVDTL.PYAPROVE': {'business_description': 'Employee code of the approver of the movement.',
                                   'legacy_annotation': 'Employee code of the approver of the movement.'},
             'PYMOVDTL.PYCLIEN1': {'business_description': 'Client/project reference code 1 for the visit (e.g., '
                                                           'U0008, B0005, J0003...).',
                                   'legacy_annotation': 'Client/project reference code 1 for the visit (e.g., U0008, '
                                                        'B0005, J0003...). internal project or client-account codes '
                                                        "specific to ERA InfoTech's client base, not a PYCODMAS "
                                                        'category.'},
             'PYMOVDTL.PYCLIEN2': {'business_description': 'Client/project reference code 2 for the visit (e.g., '
                                                           'U0008, B0005, J0003...).',
                                   'legacy_annotation': 'Client/project reference code 2 for the visit (e.g., U0008, '
                                                        'B0005, J0003...). internal project or client-account codes '
                                                        "specific to ERA InfoTech's client base, not a PYCODMAS "
                                                        'category.'},
             'PYMOVDTL.PYCLIEN3': {'business_description': 'Client/project reference code 3 for the visit (e.g., '
                                                           'U0008, B0005, J0003...).',
                                   'legacy_annotation': 'Client/project reference code 3 for the visit (e.g., U0008, '
                                                        'B0005, J0003...). internal project or client-account codes '
                                                        "specific to ERA InfoTech's client base, not a PYCODMAS "
                                                        'category.'},
             'PYMOVDTL.PYCOMCDE': {'business_description': "Company code — '200', tiny '100'/'201' sets",
                                   'legacy_annotation': "Company code — '200', tiny '100'/'201' sets",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYMOVDTL.PYEMPCDE': {'business_description': 'Employee code → PYEMPMAS.',
                                   'legacy_annotation': 'Employee code → PYEMPMAS.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYMOVDTL.PYINTIME': {'business_description': 'Actual in timestamp in office.',
                                   'legacy_annotation': 'Actual in timestamp in office. This is when the employee '
                                                        'enters the office on the day of the out of station duty.'},
             'PYMOVDTL.PYOUTTIM': {'business_description': 'Actual out timestamp from the office.',
                                   'legacy_annotation': 'Actual out timestamp from the office. This is when the '
                                                        'employee leaves the office for the out of station duty.'},
             'PYMOVDTL.PYREASON': {'business_description': 'Purpose of the movement — rich, descriptive free text '
                                                           '(meetings, UAT, technical support, presentations).',
                                   'legacy_annotation': 'Purpose of the movement — rich, descriptive free text '
                                                        '(meetings, UAT, technical support, presentations).'},
             'PYMOVDTL.PYREMARK': {'business_description': 'Additional free text for any remarks on the movement '
                                                           'application.',
                                   'legacy_annotation': 'Additional free text for any remarks on the movement '
                                                        'application.'},
             'PYMOVDTL.PYSOLVED': {'business_description': 'Resolution/outcome note — used specifically for '
                                                           'support-type visits (e.g.',
                                   'legacy_annotation': 'Resolution/outcome note — used specifically for '
                                                        'support-type visits (e.g. "the outbound traffic was '
                                                        'blocked... and was hence solved").'},
             'PYMOVDTL.TIMSTAMP': {'business_description': 'Timestamp of the last update of the application.',
                                   'legacy_annotation': 'Timestamp of the last update of the application.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYOTTRNS.PYAMOUNT': {'business_description': 'Amount assigned to the payroll component.',
                                   'legacy_annotation': 'Amount assigned to the payroll component.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['component amount'],
                                   'unit': 'BDT'},
             'PYOTTRNS.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYOTTRNS.PYDEPCDE': {},
             'PYOTTRNS.PYEFFDTE': {'business_description': 'Date from which the payroll-component assignment or '
                                                           'override is effective.',
                                   'legacy_annotation': 'Date from which the payroll-component assignment or '
                                                        'override is effective.',
                                   'semantic_role': 'date',
                                   'synonyms': ['effective date'],
                                   'temporal_role': 'effective_from'},
             'PYOTTRNS.PYEMPCDE': {'business_description': 'Employee identifier.',
                                   'legacy_annotation': 'Employee identifier.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYOTTRNS.PYERNCDE': {'business_description': 'Payroll earning or deduction component assigned by this '
                                                           'transaction.',
                                   'legacy_annotation': 'Payroll earning or deduction component assigned by this '
                                                        'transaction.',
                                   'semantic_role': 'code',
                                   'synonyms': ['payroll component']},
             'PYOTTRNS.PYEXPDTE': {'business_description': 'Date on which the payroll-component assignment or '
                                                           'override expires.',
                                   'legacy_annotation': 'Date on which the payroll-component assignment or override '
                                                        'expires.',
                                   'semantic_role': 'date',
                                   'synonyms': ['expiry date'],
                                   'temporal_role': 'effective_to'},
             'PYOTTRNS.PYOSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYOTTRNS.PYPRFLAG': {'business_description': 'Payroll-processing flag.',
                                   'legacy_annotation': 'Payroll-processing flag.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['payroll processing flag']},
             'PYOTTRNS.PYSTATUS': {'business_description': 'Status code of the payroll override or transaction.',
                                   'extended_annotation': 'Exact expansion of A/E is not sufficiently verified.',
                                   'legacy_annotation': 'Status code of the payroll override or transaction. Exact '
                                                        'expansion of A/E is not sufficiently verified.',
                                   'semantic_role': 'status',
                                   'synonyms': ['override status'],
                                   'value_semantics': {'observed_values': ['A', 'E']}},
             'PYOTTRNS.PYTSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYPCYCLE.EMPINCPC': {},
             'PYPCYCLE.MBOOKCYC': {},
             'PYPCYCLE.MBOOKFLG': {},
             'PYPCYCLE.OPRSTAMP': {'business_description': 'Operator Stamp employee code of the person who last '
                                                           'processed/updated this payroll.',
                                   'legacy_annotation': 'Operator Stamp employee code of the person who last '
                                                        'processed/updated this payroll.',
                                   'semantic_role': 'audit'},
             'PYPCYCLE.PYATNEND': {'business_description': 'Attendance-period end used by this payroll cycle.',
                                   'legacy_annotation': 'Attendance-period end used by this payroll cycle.',
                                   'semantic_role': 'date',
                                   'synonyms': ['attendance to'],
                                   'temporal_role': 'effective_to'},
             'PYPCYCLE.PYATNFLG': {},
             'PYPCYCLE.PYATNFRM': {'business_description': 'Attendance-period start used by this payroll cycle.',
                                   'legacy_annotation': 'Attendance-period start used by this payroll cycle.',
                                   'semantic_role': 'date',
                                   'synonyms': ['attendance from'],
                                   'temporal_role': 'effective_from'},
             'PYPCYCLE.PYCATCDE': {'business_description': 'Employee or category grouping for the payroll cycle.',
                                   'legacy_annotation': 'Employee or category grouping for the payroll cycle.',
                                   'semantic_role': 'code',
                                   'synonyms': ['employee category', 'payroll category']},
             'PYPCYCLE.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. '200' for ERA Infotech Ltd.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYPCYCLE.PYCURMTH': {'business_description': 'Payroll or calendar month number for the cycle.',
                                   'legacy_annotation': 'Payroll or calendar month number for the cycle.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['payroll month', 'month'],
                                   'unit': 'month'},
             'PYPCYCLE.PYCURYER': {'business_description': 'Payroll or calendar year for the cycle.',
                                   'legacy_annotation': 'Payroll or calendar year for the cycle.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['payroll year', 'year'],
                                   'unit': 'year'},
             'PYPCYCLE.PYCYCDES': {'business_description': 'Description — e.g., "STAFF SALARY" is a dominant '
                                                           'description in this column.',
                                   'legacy_annotation': 'Description — e.g., "STAFF SALARY" is a dominant '
                                                        'description in this column.'},
             'PYPCYCLE.PYEXTFLG': {},
             'PYPCYCLE.PYFNLCNT': {},
             'PYPCYCLE.PYHRSDAY': {'business_description': 'Total working hours per day in the cycle (usually the '
                                                           'normal 8 hours per day).',
                                   'legacy_annotation': 'Total working hours per day in the cycle (usually the '
                                                        'normal 8 hours per day).'},
             'PYPCYCLE.PYINTFEN': {},
             'PYPCYCLE.PYINTFST': {},
             'PYPCYCLE.PYMTHSTS': {'business_description': "Month status, 'Y' for yes and 'N' for no.",
                                   'legacy_annotation': "Month status, 'Y' for yes and 'N' for no."},
             'PYPCYCLE.PYNODAYS': {'business_description': 'Number of calendar days in the cycle.',
                                   'legacy_annotation': 'Number of calendar days in the cycle.'},
             'PYPCYCLE.PYPAYSTS': {'business_description': 'Payment status — Y (complete), P ( in-Progress), N (not '
                                                           'started).',
                                   'legacy_annotation': 'Payment status — Y (complete), P ( in-Progress), N (not '
                                                        'started).'},
             'PYPCYCLE.PYPCYCNO': {'business_description': 'Payroll-cycle identifier.',
                                   'legacy_annotation': 'Payroll-cycle identifier.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['payroll cycle', 'pay cycle']},
             'PYPCYCLE.PYPOSTFG': {'business_description': "GL-posting flag — 'N', 'Y'.",
                                   'legacy_annotation': "GL-posting flag — 'N', 'Y'."},
             'PYPCYCLE.PYPROCDY': {'business_description': 'The date the payroll was actually processed.',
                                   'legacy_annotation': 'The date the payroll was actually processed.'},
             'PYPCYCLE.PYPYENDT': {'business_description': 'Actual pay-run end date.',
                                   'legacy_annotation': 'Actual pay-run end date.'},
             'PYPCYCLE.PYPYFNAM': {},
             'PYPCYCLE.PYPYSTDT': {'business_description': 'Actual pay-run start date.',
                                   'legacy_annotation': 'Actual pay-run start date.'},
             'PYPCYCLE.PYPYTRAM': {},
             'PYPCYCLE.PYTRLCNT': {},
             'PYPCYCLE.PYWRKDYS': {'business_description': 'Scheduled working-day count for the cycle.',
                                   'legacy_annotation': 'Scheduled working-day count for the cycle.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['working days'],
                                   'unit': 'days'},
             'PYPCYCLE.PYWRKHRS': {'business_description': 'Scheduled working hours for the cycle.',
                                   'legacy_annotation': 'Scheduled working hours for the cycle.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['working hours'],
                                   'unit': 'hours'},
             'PYPCYCLE.TIMSTAMP': {'business_description': 'Timestamp of when this payroll was processed.',
                                   'legacy_annotation': 'Timestamp of when this payroll was processed.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYPRFMAS.AMOUNT01': {},
             'PYPRFMAS.AMOUNT02': {},
             'PYPRFMAS.COMPCODE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. '200' for ERA Infotech Ltd.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYPRFMAS.DCPLCODE': {'business_description': 'Discipline / education-level code.',
                                   'legacy_annotation': 'Discipline / education-level code.'},
             'PYPRFMAS.EMPLCODE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYPRFMAS.FROMDATE': {'business_description': 'Employment or study period start date.',
                                   'legacy_annotation': 'Employment or study period start date.'},
             'PYPRFMAS.JOBSCORE': {},
             'PYPRFMAS.LEVLCODE': {'business_description': 'Rank/level within the category — values 1 through 4.',
                                   'extended_annotation': 'Rank/level within the category — values 1 through 4. For '
                                                          'PCEDN, every one of 511 employees has a level-1 record '
                                                          '(base education), with counts decreasing at each higher '
                                                          'level (414 → 381 → 166), consistent with a standard '
                                                          "SSC→HSC→Bachelor's→Master's progression. For PCEXP, level "
                                                          '= the Nth prior employer listed.',
                                   'legacy_annotation': 'Rank/level within the category — values 1 through 4. For '
                                                        'PCEDN, every one of 511 employees has a level-1 record '
                                                        '(base education), with counts decreasing at each higher '
                                                        'level (414 → 381 → 166), consistent with a standard '
                                                        "SSC→HSC→Bachelor's→Master's progression. For PCEXP, level = "
                                                        'the Nth prior employer listed.'},
             'PYPRFMAS.NOOFYERS': {'business_description': 'Number of years (of study or prior employment).',
                                   'legacy_annotation': 'Number of years (of study or prior employment).'},
             'PYPRFMAS.OPRSTAMP': {'business_description': 'Operator Timestamp of who last updated the record.',
                                   'legacy_annotation': 'Operator Timestamp of who last updated the record.',
                                   'semantic_role': 'audit'},
             'PYPRFMAS.PROFCATG': {'business_description': 'Profile category.',
                                   'legacy_annotation': 'Profile category. The value `PCEDN` will mean that '
                                                        "row/record is about  Education,  or 'PCEXP' will mean that "
                                                        'row/record is about  prior Experience.'},
             'PYPRFMAS.PYPRFDGR': {},
             'PYPRFMAS.PYYRPASS': {'business_description': 'Year of passing/graduation — populated only for PCEDN '
                                                           'rows.',
                                   'legacy_annotation': 'Year of passing/graduation — populated only for PCEDN '
                                                        'rows.'},
             'PYPRFMAS.REMARKS1': {'business_description': 'For PCEXP rows, holds prior employer names ("JANATA '
                                                           'BANK", "RUPALI BANK LTD", "SONALI BANK"); for PCEDN '
                                                           'rows, holds division where educational institution is '
                                                           'situated ("CHITTAGONG", "DHAKA" observed).',
                                   'legacy_annotation': 'For PCEXP rows, holds prior employer names ("JANATA BANK", '
                                                        '"RUPALI BANK LTD", "SONALI BANK"); for PCEDN rows, holds '
                                                        'division where educational institution is situated '
                                                        '("CHITTAGONG", "DHAKA" observed).'},
             'PYPRFMAS.REMARKS2': {'business_description': 'For PCEXP rows, holds position in prior employment '
                                                           '(e.g., "SENIOR PRINCIPAL OFFICER", "ASSISTANT GENERAL '
                                                           'MANAGER"); for PCEDN rows, holds educational level '
                                                           '(e.g., "S.S.C", "H.S.C").',
                                   'legacy_annotation': 'For PCEXP rows, holds position in prior employment (e.g., '
                                                        '"SENIOR PRINCIPAL OFFICER", "ASSISTANT GENERAL MANAGER"); '
                                                        'for PCEDN rows, holds educational level (e.g., "S.S.C", '
                                                        '"H.S.C").'},
             'PYPRFMAS.REMARKS3': {'business_description': 'For PCEXP rows, holds the type of position/work/division '
                                                           'in prior employment (e.g., "OPERATIONS" , "SOFTWARE", '
                                                           'etc ); for PCEDN rows, holds the name of the educational '
                                                           'institution (e.g., "CHITTAGONG UNIVERSITY", "B.U.E.T", '
                                                           'etc).',
                                   'legacy_annotation': 'For PCEXP rows, holds the type of position/work/division '
                                                        'in  prior employment (e.g., "OPERATIONS" , "SOFTWARE", etc '
                                                        '); for PCEDN rows, holds the name of the educational '
                                                        'institution (e.g., "CHITTAGONG UNIVERSITY", "B.U.E.T", '
                                                        'etc).'},
             'PYPRFMAS.REMARKS4': {'business_description': 'Only populated for PCEDN rows, holding the grade/result '
                                                           'achieved from educational institution (e.g., "A" "A+", '
                                                           '"I", "PASSED", etc).',
                                   'legacy_annotation': 'Only populated for PCEDN rows, holding the grade/result '
                                                        'achieved from educational institution  (e.g., "A" "A+", '
                                                        '"I", "PASSED", etc).'},
             'PYPRFMAS.SKILCODE': {'business_description': 'Skill code.', 'legacy_annotation': 'Skill code.'},
             'PYPRFMAS.TIMSTAMP': {'business_description': 'Timestamp when record was last updated.',
                                   'legacy_annotation': 'Timestamp when record was last updated.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYPRFMAS.TODATEFD': {'business_description': 'Employment or study period end date.',
                                   'legacy_annotation': 'Employment or study period end date.'},
             'PYPROMAS.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYPROMAS.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYPROMAS.PYDESEND': {'business_description': 'Target or next designation reached by this promotion '
                                                           'rule.',
                                   'legacy_annotation': 'Target or next designation reached by this promotion rule.',
                                   'semantic_role': 'code',
                                   'synonyms': ['target designation', 'next designation', 'promotion designation'],
                                   'value_semantics': {'code_domain': 'DG'}},
             'PYPROMAS.PYDESSTR': {'business_description': 'Source or current designation from which the promotion '
                                                           'rule starts.',
                                   'legacy_annotation': 'Source or current designation from which the promotion rule '
                                                        'starts.',
                                   'semantic_role': 'code',
                                   'synonyms': ['source designation', 'current designation'],
                                   'value_semantics': {'code_domain': 'DG'}},
             'PYPROMAS.PYDURATN': {'business_description': 'Required duration or service-period criterion for the '
                                                           'promotion rule.',
                                   'extended_annotation': 'Values suggest a service-duration requirement; confirm '
                                                          'the unit from business logic before assigning one '
                                                          'universally.',
                                   'legacy_annotation': 'Required duration or service-period criterion for the '
                                                        'promotion rule. Values suggest a service-duration '
                                                        'requirement; confirm the unit from business logic before '
                                                        'assigning one universally.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['promotion service duration']},
             'PYPROMAS.PYENDPRD': {},
             'PYPROMAS.PYSTRPRD': {},
             'PYPROMAS.PYVALDFG': {},
             'PYPROMAS.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYPSCMAS.ERDDPRCN': {'business_description': 'Percentage of the configured benefit payable under this '
                                                           'separation condition.',
                                   'legacy_annotation': 'Percentage of the configured benefit payable under this '
                                                        'separation condition.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['benefit percentage'],
                                   'unit': 'percent'},
             'PYPSCMAS.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYPSCMAS.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYPSCMAS.PYERDDCD': {'business_description': 'Payroll benefit component to which this separation rule '
                                                           'applies.',
                                   'legacy_annotation': 'Payroll benefit component to which this separation rule '
                                                        'applies.',
                                   'semantic_role': 'code',
                                   'synonyms': ['benefit payroll component']},
             'PYPSCMAS.PYPSCCDE': {'business_description': 'Separation or post-service condition code.',
                                   'legacy_annotation': 'Separation or post-service condition code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['separation condition code']},
             'PYPSCMAS.PYPSCDES': {'business_description': 'Human-readable separation condition.',
                                   'legacy_annotation': 'Human-readable separation condition.',
                                   'semantic_role': 'label',
                                   'synonyms': ['separation reason',
                                                'post-service condition',
                                                'termination condition']},
             'PYPSCMAS.RECDTYPE': {'business_description': 'Record or rule type code.',
                                   'extended_annotation': 'Exact expansion of P/C is not sufficiently supported.',
                                   'legacy_annotation': 'Record or rule type code. Exact expansion of P/C is not '
                                                        'sufficiently supported.',
                                   'semantic_role': 'code',
                                   'synonyms': ['record type'],
                                   'value_semantics': {'observed_values': ['P', 'C']}},
             'PYPSCMAS.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYSALHLD.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYSALHLD.PYEFFDTE': {'business_description': 'Date from which salary is held.',
                                   'legacy_annotation': 'Date from which salary is held.',
                                   'semantic_role': 'date',
                                   'synonyms': ['salary hold start', 'pay hold start'],
                                   'temporal_role': 'effective_from'},
             'PYSALHLD.PYEMPCDE': {'business_description': 'Employee identifier.',
                                   'legacy_annotation': 'Employee identifier.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYSALHLD.PYEXPDTE': {'business_description': 'End or expiry date of the salary hold; null usually '
                                                           'represents an open hold.',
                                   'legacy_annotation': 'End or expiry date of the salary hold; null usually '
                                                        'represents an open hold.',
                                   'semantic_role': 'date',
                                   'synonyms': ['salary hold end', 'pay hold end'],
                                   'temporal_role': 'effective_to'},
             'PYSALHLD.PYHOLFLG': {'business_description': 'Salary-hold status or type code.',
                                   'extended_annotation': 'Do not assign literal expansions to H/S until HR or '
                                                          'payroll logic confirms them.',
                                   'legacy_annotation': 'Salary-hold status or type code. Do not assign literal '
                                                        'expansions to H/S until HR or payroll logic confirms them.',
                                   'semantic_role': 'status',
                                   'synonyms': ['salary hold status'],
                                   'value_semantics': {'observed_values': ['H', 'S']}},
             'PYSALHLD.PYOSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYSALHLD.PYTSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYSUMATN_LOG.MBOOKNUM': {'business_description': 'Passbook number, membership book reference, M-Book '
                                                               'Number.',
                                       'legacy_annotation': 'Passbook number, membership book reference, M-Book '
                                                            'Number. Declared but unused, usually null.'},
             'PYSUMATN_LOG.POSTDATE': {'business_description': 'GL posting date, ledger posting date, Post Date .',
                                       'extended_annotation': 'GL posting date, ledger posting date, Post Date . '
                                                              'E.g., the date this transaction was posted to the '
                                                              'general ledger — populated on exactly the same 12,086 '
                                                              "rows where PYPRFLAG='P', confirming POSTDATE is set "
                                                              'specifically at the GL-posting step, a stage beyond '
                                                              'ordinary "processed." Not present in PYSUMOTH\'s '
                                                              'schema — a PYSUMATN_LOG-specific column.',
                                       'legacy_annotation': 'GL posting date, ledger posting date, Post Date . E.g., '
                                                            'the date this transaction was posted to the general '
                                                            'ledger — populated on exactly the same 12,086 rows '
                                                            "where PYPRFLAG='P', confirming POSTDATE is set "
                                                            'specifically at the GL-posting step, a stage beyond '
                                                            'ordinary "processed." Not present in PYSUMOTH\'s schema '
                                                            '— a PYSUMATN_LOG-specific column.'},
             'PYSUMATN_LOG.PYACTCDE': {'business_description': 'GL account code, Account Code.',
                                       'legacy_annotation': 'GL account code, Account Code. Declared but unused, '
                                                            'usually null.'},
             'PYSUMATN_LOG.PYAMOUNT': {'business_description': 'Payment amount, posted amount, transaction amount, '
                                                               'Posted Amount.',
                                       'legacy_annotation': 'Payment amount, posted amount, transaction amount, '
                                                            'Posted Amount.'},
             'PYSUMATN_LOG.PYATNTYP': {'business_description': 'Attendance/leave/loan type tag, Attendance Type Code '
                                                               '.',
                                       'extended_annotation': 'Attendance/leave/loan type tag, Attendance Type Code '
                                                              '. E.g., a genuinely mixed-purpose field depending on '
                                                              'PYSOURCE: AT001 (regular attendance, matching '
                                                              "PYDLYATN's convention) when sourced from "
                                                              'attendance-driven payroll; LV013/LV001 (leave-type '
                                                              'codes) for leave-driven postings; '
                                                              'DD011/DD013/DD090/DD100 (deduction codes) and '
                                                              'AD004/AD005 (advance/loan type codes, matching '
                                                              'PYLONADV.PYADVCDE) for loan-driven postings. Do not '
                                                              'assume a single fixed meaning for this column — its '
                                                              'content depends entirely on PYSOURCE.',
                                       'legacy_annotation': 'Attendance/leave/loan type tag, Attendance Type Code . '
                                                            'E.g., a genuinely mixed-purpose field depending on '
                                                            'PYSOURCE: AT001 (regular attendance, matching '
                                                            "PYDLYATN's convention) when sourced from "
                                                            'attendance-driven payroll; LV013/LV001 (leave-type '
                                                            'codes) for leave-driven postings; '
                                                            'DD011/DD013/DD090/DD100 (deduction codes) and '
                                                            'AD004/AD005 (advance/loan type codes, matching '
                                                            'PYLONADV.PYADVCDE) for loan-driven postings. Do not '
                                                            'assume a single fixed meaning for this column — its '
                                                            'content depends entirely on PYSOURCE.'},
             'PYSUMATN_LOG.PYBNKCDE': {'business_description': 'Disbursing bank, payment bank code, Bank Code .',
                                       'legacy_annotation': 'Disbursing bank, payment bank code, Bank Code . E.g., '
                                                            "dominant value 'BN049' , followed by 'BN004', 'BN003', "
                                                            "'BN023', 'BN201'.Composite code → PYCODMAS "
                                                            "PYHDRCDE='BN'."},
             'PYSUMATN_LOG.PYCATCDE': {'business_description': 'Employee category, staff classification, Employee '
                                                               'Category Code .',
                                       'legacy_annotation': 'Employee category, staff classification, Employee '
                                                            'Category Code . E.g., employee category code at time of '
                                                            "posting. Composite code → PYCODMAS PYHDRCDE='CT'"},
             'PYSUMATN_LOG.PYCOMCDE': {'business_description': 'Company code.',
                                       'legacy_annotation': "Company code. Constant '200'.",
                                       'semantic_role': 'code',
                                       'synonyms': ['company code', 'entity code']},
             'PYSUMATN_LOG.PYCSTCDE': {'business_description': 'Cost center code.',
                                       'legacy_annotation': "Cost center code. Constant '201'."},
             'PYSUMATN_LOG.PYEMPCDE': {'business_description': 'Employee code.',
                                       'legacy_annotation': 'Employee code.',
                                       'semantic_role': 'identifier',
                                       'synonyms': ['employee code',
                                                    'employee ID',
                                                    'staff code',
                                                    'personnel number']},
             'PYSUMATN_LOG.PYFRMDTE': {'business_description': 'Period start date, from date, Posting Period From '
                                                               'Date .',
                                       'legacy_annotation': 'Period start date, from date, Posting Period From Date '
                                                            '. E.g., start date of the period this posting covers.'},
             'PYSUMATN_LOG.PYNTRIPS': {'business_description': 'Travel trip count, LFA trip count, Number of Trips .',
                                       'legacy_annotation': 'Travel trip count, LFA trip count, Number of Trips . '
                                                            'E.g., populated on only 12 of 332,473 rows; an '
                                                            'LFA-travel-specific field that rarely applies outside '
                                                            'PYSUMOTH-style postings.'},
             'PYSUMATN_LOG.PYOSTAMP': {'business_description': 'Posted-by operator, creating user, audit operator, '
                                                               'Operator Stamp .',
                                       'legacy_annotation': 'Posted-by operator, creating user, audit operator, '
                                                            'Operator Stamp . Employee ID of operator of who last '
                                                            'posted/updated this row.',
                                       'semantic_role': 'audit'},
             'PYSUMATN_LOG.PYPAYMOD': {'business_description': 'Payment method, disbursement mode, Payment Mode .',
                                       'legacy_annotation': 'Payment method, disbursement mode, Payment Mode . E.g., '
                                                            "'B' (Bank)."},
             'PYSUMATN_LOG.PYPRCMTH': {'business_description': 'Pay month, Salary month, Payroll processing month '
                                                               '(numeric, 1–12).',
                                       'legacy_annotation': 'Pay month, Salary month, Payroll processing month '
                                                            '(numeric, 1–12).'},
             'PYSUMATN_LOG.PYPRCYCL': {'business_description': 'Payroll cycle number (1/2/3), matching the '
                                                               "employee's category-based payroll batch — 2 "
                                                               '(CT002/Officer), 1 (CT001/Executive), 3 '
                                                               '(CT003/Support Staff).',
                                       'legacy_annotation': "Payroll cycle number (1/2/3), matching the employee's "
                                                            'category-based payroll batch — 2 (CT002/Officer), 1 '
                                                            '(CT001/Executive), 3 (CT003/Support Staff). Same '
                                                            'relationship confirmed across PYERRLOG and PYPCYCLE.'},
             'PYSUMATN_LOG.PYPRCYER': {'business_description': 'Pay year, Salary year, Payroll processing year '
                                                               '(4-digit).',
                                       'legacy_annotation': 'Pay year, Salary year, Payroll processing year '
                                                            '(4-digit).'},
             'PYSUMATN_LOG.PYPRFLAG': {'business_description': 'Processed flag, posting status, Processed Flag .',
                                       'legacy_annotation': 'Processed flag, posting status, Processed Flag . E.g., '
                                                            '\'Y\' (fully processed) or \'P\' ("Posted to GL," since '
                                                            "this value's row count matches POSTDATE's populated-row "
                                                            'count exactly).'},
             'PYSUMATN_LOG.PYREFERN': {'business_description': 'Payment reference, bank transaction reference, '
                                                               'Reference Number .',
                                       'legacy_annotation': 'Payment reference, bank transaction reference, '
                                                            'Reference Number . E.g., structured format embedding a '
                                                            "date (e.g. 'AD1A000012927102013' encodes 27-Oct-2013) "
                                                            'plus a sequence — a genuine bank transaction '
                                                            'reference.'},
             'PYSUMATN_LOG.PYREJOIN': {'business_description': 'Rejoining date, Employee Rejoin Date.',
                                       'legacy_annotation': 'Rejoining date, Employee Rejoin Date. Declared but '
                                                            'unused, usually null.'},
             'PYSUMATN_LOG.PYSOURCE': {'business_description': 'Source module, posting origin, originating '
                                                               'subsystem, Source Code .',
                                       'extended_annotation': 'Source module, posting origin, originating subsystem, '
                                                              "Source Code . E.g.,  'FXTRNS' (from PYFXTRNS's "
                                                              "standing earning/deduction assignments), 'PAYIMG' (an "
                                                              'image/scan-based or imported payroll batch, not '
                                                              "otherwise seen in this project), 'LONADV' (from "
                                                              "PYLONADV loan/advance installments), 'PAYROL' (the "
                                                              'standard monthly payroll run), \'VRTRNS \'("Variable '
                                                              'Transactions" — not otherwise documented in this '
                                                              'project, likely one-off/ad-hoc earning or deduction '
                                                              "entries), 'ARREAR' (arrears postings), 'OTTRNS' (from "
                                                              "PYOTTRNS's standing deduction overrides), 'GRWDTL' "
                                                              "(from PYGRWDTL's HR-change component postings).",
                                       'legacy_annotation': 'Source module, posting origin, originating subsystem, '
                                                            "Source Code . E.g.,  'FXTRNS' (from PYFXTRNS's standing "
                                                            "earning/deduction assignments), 'PAYIMG' (an "
                                                            'image/scan-based or imported payroll batch, not '
                                                            "otherwise seen in this project), 'LONADV' (from "
                                                            "PYLONADV loan/advance installments), 'PAYROL' (the "
                                                            'standard monthly payroll run), \'VRTRNS \'("Variable '
                                                            'Transactions" — not otherwise documented in this '
                                                            'project, likely one-off/ad-hoc earning or deduction '
                                                            "entries), 'ARREAR' (arrears postings), 'OTTRNS' (from "
                                                            "PYOTTRNS's standing deduction overrides), 'GRWDTL' "
                                                            "(from PYGRWDTL's HR-change component postings)."},
             'PYSUMATN_LOG.PYTODATE': {'business_description': 'Period end date, to date, Posting Period To Date .',
                                       'legacy_annotation': 'Period end date, to date, Posting Period To Date . '
                                                            'E.g., end date of the period this posting covers.'},
             'PYSUMATN_LOG.PYTRNCDE': {'business_description': 'Transaction code.',
                                       'legacy_annotation': 'Transaction code. Declared but unused, usually null.'},
             'PYSUMATN_LOG.PYTSTAMP': {'business_description': 'Posting timestamp, creation timestamp, audit '
                                                               'timestamp, Timestamp .',
                                       'legacy_annotation': 'Posting timestamp, creation timestamp, audit timestamp, '
                                                            'Timestamp . E.g., the date/time this row was '
                                                            'created/posted/updated.',
                                       'semantic_role': 'audit',
                                       'temporal_role': 'audit_timestamp'},
             'PYSUMATN_LOG.PYTYPCDE': {'business_description': 'Earning code, deduction code, pay component code, '
                                                               'Payroll component type code .',
                                       'extended_annotation': 'Earning code, deduction code, pay component code, '
                                                              'Payroll component type code . E.g., dominant values '
                                                              "include 'ER990'/'ER999' (rollup/summary earning "
                                                              "codes), 'ER016'/'DD014' (Provident Fund "
                                                              "employer/employee contribution, matching PYFNDPRF's "
                                                              "codes exactly), 'DD009', 'ER000', 'ER007', 'ER001', "
                                                              "'ER012', 'ER013' (the same standard PYCMPDEF "
                                                              'compensation-component set seen throughout this '
                                                              'project). Composite code → PYCODMAS '
                                                              "PYHDRCDE='ER'/'DD'.",
                                       'legacy_annotation': 'Earning code, deduction code, pay component code, '
                                                            'Payroll component type code . E.g., dominant values '
                                                            "include 'ER990'/'ER999' (rollup/summary earning codes), "
                                                            "'ER016'/'DD014' (Provident Fund employer/employee "
                                                            "contribution, matching PYFNDPRF's codes exactly), "
                                                            "'DD009', 'ER000', 'ER007', 'ER001', 'ER012', 'ER013' "
                                                            '(the same standard PYCMPDEF compensation-component set '
                                                            'seen throughout this project). Composite code → '
                                                            "PYCODMAS PYHDRCDE='ER'/'DD'."},
             'PYSUMATN_LOG.PYWHOURS': {'business_description': 'Work hours, proration hours, proration days, Working '
                                                               'Hours.',
                                       'legacy_annotation': 'Work hours, proration hours, proration days, Working '
                                                            'Hours.'},
             'PYSUMOTH.MBOOKNUM': {'business_description': '"M-Book" number, usually null.',
                                   'legacy_annotation': '"M-Book" number, usually null.'},
             'PYSUMOTH.PYACTCDE': {'business_description': 'Account code.',
                                   'legacy_annotation': "Account code. Declared but unused in this table's data. All "
                                                        'null.'},
             'PYSUMOTH.PYAMOUNT': {'business_description': 'The posted monetary amount, payment amount, bonus '
                                                           'amount, LFA amount.',
                                   'legacy_annotation': 'The posted monetary amount, payment amount, bonus amount, '
                                                        'LFA amount.'},
             'PYSUMOTH.PYATNTYP': {'business_description': 'Component type echo.',
                                   'legacy_annotation': 'Component type echo. Holds the same value as PYTYPCDE for '
                                                        'the specific (non-rollup) bonus/LFA code being posted — '
                                                        'effectively a duplicate/echo of the real component code, '
                                                        'not an attendance-type field despite the "ATN" in the '
                                                        'name.'},
             'PYSUMOTH.PYBNKCDE': {'business_description': 'Disbursing bank, payment bank code.',
                                   'legacy_annotation': 'Disbursing bank, payment bank code. Bank code for '
                                                        "disbursement, composite → PYCODMAS PYHDRCDE='BN'. "
                                                        "(e.g,'BN049')."},
             'PYSUMOTH.PYCATCDE': {'business_description': 'Employee category, staff classification.',
                                   'legacy_annotation': 'Employee category, staff classification. Employee category '
                                                        'code at time of posting (CT001/CT002/CT003) → PYCODMAS '
                                                        "PYHDRCDE='CT'."},
             'PYSUMOTH.PYCOMCDE': {'business_description': 'Company code.',
                                   'legacy_annotation': "Company code. Constant '200'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYSUMOTH.PYCSTCDE': {'business_description': 'Cost center code.',
                                   'legacy_annotation': "Cost center code. Constant '201'."},
             'PYSUMOTH.PYEMPCDE': {'business_description': 'Employee code.',
                                   'legacy_annotation': 'Employee code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYSUMOTH.PYFRMDTE': {'business_description': 'Period start date, from date.',
                                   'legacy_annotation': 'Period start date, from date. Start date of the period this '
                                                        'posting covers.'},
             'PYSUMOTH.PYNTRIPS': {'business_description': 'Number of trips.',
                                   'legacy_annotation': 'Number of trips. Likely relevant only for LFA '
                                                        'travel-related postings not present in this data.'},
             'PYSUMOTH.PYOSTAMP': {'business_description': 'Operator/module stamp recording the employee ID of who '
                                                           'or what posted this row.',
                                   'legacy_annotation': 'Operator/module stamp recording the employee ID of who or '
                                                        'what posted this row.',
                                   'semantic_role': 'audit'},
             'PYSUMOTH.PYPAYMOD': {'business_description': 'Payment mode.',
                                   'legacy_annotation': "Payment mode. Constant 'B' (Bank) across all rows."},
             'PYSUMOTH.PYPRCMTH': {'business_description': 'Payroll processing month (numeric, 1–12) for this '
                                                           'posting.',
                                   'legacy_annotation': 'Payroll processing month (numeric, 1–12) for this posting. '
                                                        'Pay month, salary month.'},
             'PYSUMOTH.PYPRCYCL': {'business_description': "Payroll cycle number (1/2/3), matching the employee's "
                                                           'category-based payroll batch — 2 (CT002/Officer), 1 '
                                                           '(CT001/Executive), 3 (CT003/Support Staff).',
                                   'legacy_annotation': "Payroll cycle number (1/2/3), matching the employee's "
                                                        'category-based payroll batch — 2 (CT002/Officer), 1 '
                                                        '(CT001/Executive), 3 (CT003/Support Staff). Same '
                                                        'relationship confirmed across PYERRLOG and PYPCYCLE.'},
             'PYSUMOTH.PYPRCYER': {'business_description': 'Payroll processing year (4-digit) for this posting.',
                                   'legacy_annotation': 'Payroll processing year (4-digit) for this posting. Pay '
                                                        'year, salary year.'},
             'PYSUMOTH.PYPRFLAG': {'business_description': 'Processed flag.',
                                   'legacy_annotation': "Processed flag. 'Y' when the payment is processed."},
             'PYSUMOTH.PYREFERN': {'business_description': 'Reference number, usually null.',
                                   'legacy_annotation': 'Reference number, usually null.'},
             'PYSUMOTH.PYREJOIN': {'business_description': 'Employee rejoin date.',
                                   'legacy_annotation': 'Employee rejoin date. Usually null as it is declared but '
                                                        'unused.'},
             'PYSUMOTH.PYSOURCE': {'business_description': 'Source module, posting origin.',
                                   'legacy_annotation': 'Source module, posting origin. The originating '
                                                        "process/module that created this posting — 'BNSDTL' (from "
                                                        "the bonus table PYBNSDTL) or 'LEVAPP' (from leave/LFA "
                                                        'approval processing).'},
             'PYSUMOTH.PYTODATE': {'business_description': 'Period end date, to date.',
                                   'legacy_annotation': 'Period end date, to date. End date of the period this '
                                                        'posting covers.'},
             'PYSUMOTH.PYTRNCDE': {'business_description': 'Transaction code.',
                                   'legacy_annotation': 'Transaction code.'},
             'PYSUMOTH.PYTSTAMP': {'business_description': 'Posting timestamp, creation timestamp, audit timestamp '
                                                           'this row was created/posted.',
                                   'legacy_annotation': 'Posting timestamp, creation timestamp, audit timestamp this '
                                                        'row was created/posted.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYSUMOTH.PYTYPCDE': {'business_description': 'Payroll component type code, earning code, pay component '
                                                           'code, bonus code.',
                                   'extended_annotation': 'Payroll component type code, earning code, pay component '
                                                          'code, bonus code. Values: ER999 (a summary/rollup earning '
                                                          'code, always posted alongside the specific bonus code — '
                                                          'same rollup role ER999 plays in PYCSTALL), ER017 (the '
                                                          'standard/recurring bonus code — matches '
                                                          "PYBNSDTL.PYBNSCDE's dominant value), ER055 ( an "
                                                          'LFA-related earning code), ER018 ( the special bonus type '
                                                          'that also triggers PYBNSGRD eligibility updates). '
                                                          "Composite code → PYCODMAS PYHDRCDE='ER'.",
                                   'legacy_annotation': 'Payroll component type code, earning code, pay component '
                                                        'code, bonus code. Values: ER999 (a summary/rollup earning '
                                                        'code, always posted alongside the specific bonus code — '
                                                        'same rollup role ER999 plays in PYCSTALL), ER017 (the '
                                                        "standard/recurring bonus code — matches PYBNSDTL.PYBNSCDE's "
                                                        'dominant value), ER055 ( an LFA-related earning code), '
                                                        'ER018 ( the special bonus type that also triggers PYBNSGRD '
                                                        'eligibility updates). Composite code → PYCODMAS '
                                                        "PYHDRCDE='ER'."},
             'PYSUMOTH.PYWHOURS': {'business_description': 'Working hours.',
                                   'legacy_annotation': "Working hours. Declared but unused in this table's data. "
                                                        'All null.'},
             'PYTAXDTL.OPRSTAMP': {'business_description': 'Created-by operator, audit operator, Operator Stamp .',
                                   'legacy_annotation': 'Created-by operator, audit operator, Operator Stamp . E.g., '
                                                        'operator code that created/processed this tax line.',
                                   'semantic_role': 'audit'},
             'PYTAXDTL.PYARRFLG': {'business_description': 'Arrears flag, retroactive adjustment flag, Arrears Flag.',
                                   'extended_annotation': 'Arrears flag, retroactive adjustment flag, Arrears Flag. '
                                                          "E.g., 'N' or 'Y' (a retroactive/arrears tax adjustment). "
                                                          'Part of the primary key, meaning a genuine arrears '
                                                          'correction can coexist with the original tax line for the '
                                                          'same employee/component/month without overwriting it.',
                                   'legacy_annotation': 'Arrears flag, retroactive adjustment flag, Arrears Flag. '
                                                        "E.g., 'N' or 'Y' (a retroactive/arrears tax adjustment). "
                                                        'Part of the primary key, meaning a genuine arrears '
                                                        'correction can coexist with the original tax line for the '
                                                        'same employee/component/month without overwriting it.'},
             'PYTAXDTL.PYCALDTE': {'business_description': 'Calculation date, tax period end date, Calculation Date '
                                                           '.',
                                   'legacy_annotation': 'Calculation date, tax period end date, Calculation Date . '
                                                        'E.g., a proper DATE type, always the last day of the '
                                                        'relevant month.'},
             'PYTAXDTL.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. Constant '200'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTAXDTL.PYDOCDTE': {'business_description': 'Document period, tax document date, Document Date .',
                                   'extended_annotation': 'Document period, tax document date, Document Date . E.g., '
                                                          'stored as 6-character text in MMYYYY format (e.g. '
                                                          "'032012' = March 2012) — not a native date type, and not "
                                                          'zero-padded consistently in all cases; must be parsed as '
                                                          'text (SUBSTR/TO_DATE with an explicit format mask), not '
                                                          'compared directly against a DATE column.',
                                   'legacy_annotation': 'Document period, tax document date, Document Date . E.g., '
                                                        "stored as 6-character text in MMYYYY format (e.g. '032012' "
                                                        '= March 2012) — not a native date type, and not zero-padded '
                                                        'consistently in all cases; must be parsed as text '
                                                        '(SUBSTR/TO_DATE with an explicit format mask), not compared '
                                                        'directly against a DATE column.'},
             'PYTAXDTL.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYTAXDTL.PYERDDCD': {'business_description': 'Taxable earning code, pay component code, '
                                                           'Earning/Deduction Code .',
                                   'extended_annotation': 'Taxable earning code, pay component code, '
                                                          'Earning/Deduction Code . E.g., the pay-structure earning '
                                                          'component this tax line applies to — dominant codes '
                                                          '(ER000, ER001, ER007, ER012, ER016, ER009, ER002, ER013) '
                                                          'are the same standard PYCMPDEF compensation-package '
                                                          'components used for LFA calculation in PYLFADTL. '
                                                          "Composite code → PYCODMAS PYHDRCDE='ER'",
                                   'legacy_annotation': 'Taxable earning code, pay component code, Earning/Deduction '
                                                        'Code . E.g., the pay-structure earning component this tax '
                                                        'line applies to — dominant codes (ER000, ER001, ER007, '
                                                        'ER012, ER016, ER009, ER002, ER013) are the same standard '
                                                        'PYCMPDEF compensation-package components used for LFA '
                                                        'calculation in PYLFADTL. Composite code → PYCODMAS '
                                                        "PYHDRCDE='ER'"},
             'PYTAXDTL.PYTAXAMT': {'business_description': 'Tax amount, withheld tax, deducted tax, Tax Amount in '
                                                           'BDT.',
                                   'legacy_annotation': 'Tax amount, withheld tax, deducted tax, Tax Amount in BDT.'},
             'PYTAXDTL.PYTAXSTS': {'business_description': 'Taxable flag, tax applicability, Tax Status .',
                                   'legacy_annotation': "Taxable flag, tax applicability, Tax Status . E.g., 'Y' "
                                                        "(taxable) or 'N' (non-taxable/exempt)."},
             'PYTAXDTL.TIMSTAMP': {'business_description': 'Creation timestamp, audit timestamp, Timestamp .',
                                   'legacy_annotation': 'Creation timestamp, audit timestamp, Timestamp . E.g., the '
                                                        'date/time this row was created/processed.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTEMLAT.OPRSTAMP': {'business_description': 'Calculation run operator, recalculation source, audit '
                                                           'operator, Operator Stamp .',
                                   'extended_annotation': 'Calculation run operator, recalculation source, audit '
                                                          'operator, Operator Stamp . E.g., operator/process code '
                                                          'that produced this specific version of the record — part '
                                                          'of the primary key here (unlike in most other tables in '
                                                          'this schema), directly enabling the same employee-day to '
                                                          'be recalculated and stored multiple times. Six distinct '
                                                          'values observed, mixing batch/system codes (SYSTEM) and '
                                                          'individual operator codes (000237; 000472; 000476; '
                                                          '000016; 000241).',
                                   'legacy_annotation': 'Calculation run operator, recalculation source, audit '
                                                        'operator, Operator Stamp . E.g., operator/process code that '
                                                        'produced this specific version of the record — part of the '
                                                        'primary key here (unlike in most other tables in this '
                                                        'schema), directly enabling the same employee-day to be '
                                                        'recalculated and stored multiple times. Six distinct values '
                                                        'observed, mixing batch/system codes (SYSTEM) and individual '
                                                        'operator codes (000237; 000472; 000476; 000016; 000241).',
                                   'semantic_role': 'audit'},
             'PYTEMLAT.PYABSENT': {'business_description': 'Absent flag, absence indicator, Absent Flag.',
                                   'legacy_annotation': 'Absent flag, absence indicator, Absent Flag.  E.g., `1` or '
                                                        '`0` Boolean values indicating whether the employee was '
                                                        'marked absent or not.'},
             'PYTEMLAT.PYATNDTE': {'business_description': 'Attendance date, calculation date, Attendance Date .',
                                   'legacy_annotation': 'Attendance date, calculation date, Attendance Date . E.g., '
                                                        'the calendar date this attendance record covers.'},
             'PYTEMLAT.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTEMLAT.PYDESCDE': {'business_description': 'Designation code, job title code, Designation Code .',
                                   'legacy_annotation': 'Designation code, job title code, Designation Code . E.g., '
                                                        'designation code at time of this attendance record. '
                                                        "Composite code → PYCODMAS PYHDRCDE='DG'"},
             'PYTEMLAT.PYDIVCDE': {'business_description': 'Division code, Division Code .',
                                   'legacy_annotation': 'Division code, Division Code . E.g., composite format, 100% '
                                                        "populated. Composite code → PYCODMAS PYHDRCDE='DV'."},
             'PYTEMLAT.PYEARLEX': {'business_description': 'Early exit flag, early departure indicator, Early Exit '
                                                           'Flag.',
                                   'legacy_annotation': 'Early exit flag, early departure indicator, Early Exit '
                                                        'Flag. E.g., `1` or `0` Boolean values indicating whether '
                                                        'early exit was done or not.'},
             'PYTEMLAT.PYEMPCDE': {'business_description': 'Employee Code.',
                                   'legacy_annotation': 'Employee Code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYTEMLAT.PYEMPNAM': {'business_description': 'Employee name, staff name, Employee Name .',
                                   'legacy_annotation': 'Employee name, staff name, Employee Name . E.g., full name, '
                                                        'denormalized onto each row.'},
             'PYTEMLAT.PYGRDCD1': {'business_description': 'Grade code, Grade Code 1 .',
                                   'legacy_annotation': 'Grade code, Grade Code 1 . E.g., composite format, 100% '
                                                        "populated in this export (consistent with the table's date "
                                                        "range starting after PYATNYER's 2019 cutoff for this same "
                                                        "column). Composite code → PYCODMAS PYHDRCDE='GR'."},
             'PYTEMLAT.PYGRDCDE': {'business_description': 'Grade description, team description, Grade Code .',
                                   'legacy_annotation': 'Grade description, team description, Grade Code . E.g., '
                                                        'free text (same role as its namesake in PYATNYER, not a '
                                                        'composite code in this position).'},
             'PYTEMLAT.PYHOLDAY': {'business_description': 'Holiday flag, non-working day indicator, Holiday Flag.',
                                   'legacy_annotation': 'Holiday flag, non-working day indicator, Holiday Flag. '
                                                        'E.g., `1` or `0` Boolean values indicating whether the date '
                                                        'was a holiday or not (Friday/Saturday).'},
             'PYTEMLAT.PYINTIME': {'business_description': 'Clock-in time, punch-in time, In Time .',
                                   'legacy_annotation': 'Clock-in time, punch-in time, In Time . E.g., clock-in '
                                                        'timestamp for the day, where available.'},
             'PYTEMLAT.PYJOINDT': {'business_description': 'Date of joining, hire date, Join Date .',
                                   'legacy_annotation': "Date of joining, hire date, Join Date . E.g., employee's "
                                                        'date of joining, denormalized onto the row.'},
             'PYTEMLAT.PYLATEFL': {'business_description': 'Late flag, tardy flag, late arrival indicator, Late Flag '
                                                           '.',
                                   'legacy_annotation': 'Late flag, tardy flag, late arrival indicator, Late Flag . '
                                                        'E.g., E.g., `1` or `0` Boolean values indicating whether '
                                                        'late or not.'},
             'PYTEMLAT.PYONLEAV': {'business_description': 'On leave flag, leave day indicator, On Leave Flag.',
                                   'legacy_annotation': 'On leave flag, leave day indicator, On Leave Flag. E.g., '
                                                        '`1` or `0` Boolean values indicating whether leave as taken '
                                                        'or not.'},
             'PYTEMLAT.PYOUTTIM': {'business_description': 'Clock-out time, punch-out time, Out Time .',
                                   'legacy_annotation': 'Clock-out time, punch-out time, Out Time . E.g., clock-out '
                                                        'timestamp for the day, where available.'},
             'PYTEMLAT.PYPRESEN': {'business_description': 'Present flag, attendance present indicator, Present Flag '
                                                           '.',
                                   'legacy_annotation': 'Present flag, attendance present indicator, Present Flag . '
                                                        'E.g., `1` or `0` Boolean values indicating presence.'},
             'PYTEMLAT.TIMSTAMP': {'business_description': 'Calculation timestamp, recalculation timestamp, '
                                                           'Timestamp .',
                                   'legacy_annotation': 'Calculation timestamp, recalculation timestamp, Timestamp . '
                                                        'E.g., the date/time this specific version of the record was '
                                                        'created.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTRNBAK.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTRNBAK.PYBRANCD': {},
             'PYTRNBAK.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTRNBAK.PYCRSDES': {'business_description': 'Course or training title and description.',
                                   'legacy_annotation': 'Course or training title and description.',
                                   'semantic_role': 'label',
                                   'synonyms': ['course', 'training course', 'training name']},
             'PYTRNBAK.PYCRSORG': {'business_description': 'Training course organization or provider.',
                                   'legacy_annotation': 'Training course organization or provider.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['training provider', 'course organization']},
             'PYTRNBAK.PYCRSPLC': {'business_description': 'Location or place of the training course.',
                                   'extended_annotation': 'Do not infer overseas training merely because the '
                                                          'location is outside Dhaka; use an explicit verified '
                                                          'training-type semantic when available.',
                                   'legacy_annotation': 'Location or place of the training course. Do not infer '
                                                        'overseas training merely because the location is outside '
                                                        'Dhaka; use an explicit verified training-type semantic when '
                                                        'available.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['training location', 'course location']},
             'PYTRNBAK.PYCRSTYP': {'business_description': 'Course or training type code.',
                                   'extended_annotation': 'Do not hard-code expansions of the letters without '
                                                          'business confirmation.',
                                   'legacy_annotation': 'Course or training type code. Do not hard-code expansions '
                                                        'of the letters without business confirmation.',
                                   'semantic_role': 'code',
                                   'synonyms': ['training type'],
                                   'value_semantics': {'observed_values': ['T', 'O', 'W']}},
             'PYTRNBAK.PYDEPCDE': {},
             'PYTRNBAK.PYDGSCDE': {},
             'PYTRNBAK.PYEMPCDE': {'business_description': 'Employee identifier.',
                                   'legacy_annotation': 'Employee identifier.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYTRNBAK.PYEMPGRD': {},
             'PYTRNBAK.PYENDDTE': {'business_description': 'Training end date.',
                                   'legacy_annotation': 'Training end date.',
                                   'semantic_role': 'date',
                                   'synonyms': ['course end'],
                                   'temporal_role': 'effective_to'},
             'PYTRNBAK.PYINSRMK': {},
             'PYTRNBAK.PYINTEXT': {},
             'PYTRNBAK.PYMGTRMK': {},
             'PYTRNBAK.PYMRTPOS': {},
             'PYTRNBAK.PYOBTMRK': {'business_description': 'Marks or score obtained in the training.',
                                   'legacy_annotation': 'Marks or score obtained in the training.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['obtained marks', 'training score']},
             'PYTRNBAK.PYSERNUM': {'business_description': 'Sequence identifier of the employee training record.',
                                   'legacy_annotation': 'Sequence identifier of the employee training record.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['training sequence']},
             'PYTRNBAK.PYSTRDTE': {'business_description': 'Training start date.',
                                   'legacy_annotation': 'Training start date.',
                                   'semantic_role': 'date',
                                   'synonyms': ['course start'],
                                   'temporal_role': 'effective_from'},
             'PYTRNBAK.PYTOTMRK': {'business_description': 'Total possible marks or score for the training.',
                                   'legacy_annotation': 'Total possible marks or score for the training.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['total marks']},
             'PYTRNBAK.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXAMST.HEADSTAS': {'business_description': 'Tax-rule heading or status flag.',
                                   'extended_annotation': 'Exact business expansion is not confirmed.',
                                   'legacy_annotation': 'Tax-rule heading or status flag. Exact business expansion '
                                                        'is not confirmed.',
                                   'semantic_role': 'status',
                                   'synonyms': ['tax rule status'],
                                   'value_semantics': {'observed_values': []}},
             'PYTXAMST.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTXAMST.PYCLACDE': {'business_description': 'Tax-class code used to group tax-treatment rules.',
                                   'legacy_annotation': 'Tax-class code used to group tax-treatment rules.',
                                   'semantic_role': 'code',
                                   'synonyms': ['tax class']},
             'PYTXAMST.PYCNTXAM': {'business_description': 'Configured constant or tax-free threshold amount used by '
                                                           'this rule.',
                                   'legacy_annotation': 'Configured constant or tax-free threshold amount used by '
                                                        'this rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax threshold amount'],
                                   'unit': 'BDT'},
             'PYTXAMST.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXAMST.PYEFFDTE': {'business_description': 'Start date of this tax-treatment rule.',
                                   'legacy_annotation': 'Start date of this tax-treatment rule.',
                                   'semantic_role': 'date',
                                   'synonyms': ['effective date'],
                                   'temporal_role': 'effective_from'},
             'PYTXAMST.PYERDDCD': {'business_description': 'Payroll earning or deduction component whose tax '
                                                           'treatment is configured.',
                                   'legacy_annotation': 'Payroll earning or deduction component whose tax treatment '
                                                        'is configured.',
                                   'semantic_role': 'code',
                                   'synonyms': ['taxed payroll component']},
             'PYTXAMST.PYEXPDTE': {'business_description': 'End date of this tax-treatment rule.',
                                   'legacy_annotation': 'End date of this tax-treatment rule.',
                                   'semantic_role': 'date',
                                   'synonyms': ['expiry date'],
                                   'temporal_role': 'effective_to'},
             'PYTXAMST.PYGRSPRC': {'business_description': 'Gross-percentage parameter in the tax-treatment rule.',
                                   'legacy_annotation': 'Gross-percentage parameter in the tax-treatment rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['gross percentage'],
                                   'unit': 'percent'},
             'PYTXAMST.PYTAXFLG': {'business_description': 'Tax applicability or processing flag.',
                                   'extended_annotation': 'Exact business expansion is not confirmed.',
                                   'legacy_annotation': 'Tax applicability or processing flag. Exact business '
                                                        'expansion is not confirmed.',
                                   'semantic_role': 'flag',
                                   'synonyms': ['tax flag']},
             'PYTXAMST.PYTXDBAM': {'business_description': 'Percentage or base-amount parameter of the tax rule.',
                                   'legacy_annotation': 'Percentage or base-amount parameter of the tax rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax base parameter']},
             'PYTXAMST.PYTXDBCD': {'business_description': 'Related deduction or base component used by the tax '
                                                           'rule.',
                                   'legacy_annotation': 'Related deduction or base component used by the tax rule.',
                                   'semantic_role': 'code',
                                   'synonyms': ['tax deduction base component']},
             'PYTXAMST.PYTXDBFX': {'business_description': 'Fixed amount parameter of the tax rule.',
                                   'legacy_annotation': 'Fixed amount parameter of the tax rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['fixed tax amount'],
                                   'unit': 'BDT'},
             'PYTXAMST.PYTXERCD': {'business_description': 'Related earning component used by the tax rule.',
                                   'legacy_annotation': 'Related earning component used by the tax rule.',
                                   'semantic_role': 'code',
                                   'synonyms': ['tax earning component']},
             'PYTXAMST.PYTXERPR': {'business_description': 'Percentage applied to the related tax earning component.',
                                   'legacy_annotation': 'Percentage applied to the related tax earning component.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax earning percentage'],
                                   'unit': 'percent'},
             'PYTXAMST.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXDSMS.DSRNDTYP': {'business_description': 'Rule period or frequency code.',
                                   'extended_annotation': 'Likely monthly/yearly semantics; do not expand unless '
                                                          'confirmed.',
                                   'legacy_annotation': 'Rule period or frequency code. Likely monthly/yearly '
                                                        'semantics; do not expand unless confirmed.',
                                   'semantic_role': 'code',
                                   'synonyms': ['rule frequency'],
                                   'value_semantics': {'observed_values': ['M', 'Y']}},
             'PYTXDSMS.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTXDSMS.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXDSMS.PYDCFXAM': {'business_description': 'Fixed amount configured by the designation tax rule.',
                                   'legacy_annotation': 'Fixed amount configured by the designation tax rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['fixed tax deduction amount'],
                                   'unit': 'BDT'},
             'PYTXDSMS.PYDCPERC': {'business_description': 'Percentage configured by the designation tax rule.',
                                   'legacy_annotation': 'Percentage configured by the designation tax rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax deduction percentage'],
                                   'unit': 'percent'},
             'PYTXDSMS.PYDESCDE': {'business_description': 'Designation to which this tax deduction or exemption '
                                                           'rule applies.',
                                   'legacy_annotation': 'Designation to which this tax deduction or exemption rule '
                                                        'applies.',
                                   'semantic_role': 'code',
                                   'synonyms': ['designation'],
                                   'value_semantics': {'code_domain': 'DG'}},
             'PYTXDSMS.PYDSTYPE': {'business_description': 'Tax deduction or exemption rule type.',
                                   'legacy_annotation': 'Tax deduction or exemption rule type.',
                                   'semantic_role': 'code',
                                   'synonyms': ['tax rule type'],
                                   'value_semantics': {'observed_values': ['DR001', 'DR002']}},
             'PYTXDSMS.PYEFFDTE': {'business_description': 'Start date of this designation tax rule.',
                                   'legacy_annotation': 'Start date of this designation tax rule.',
                                   'semantic_role': 'date',
                                   'synonyms': ['effective date'],
                                   'temporal_role': 'effective_from'},
             'PYTXDSMS.PYEXPDTE': {'business_description': 'End date of this designation tax rule.',
                                   'legacy_annotation': 'End date of this designation tax rule.',
                                   'semantic_role': 'date',
                                   'synonyms': ['expiry date'],
                                   'temporal_role': 'effective_to'},
             'PYTXDSMS.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXDSPB.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTXDSPB.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXDSPB.PYDESCDE': {'business_description': 'Designation associated with this tax-benefit override.',
                                   'legacy_annotation': 'Designation associated with this tax-benefit override.',
                                   'semantic_role': 'code',
                                   'synonyms': ['designation'],
                                   'value_semantics': {'code_domain': 'DG'}},
             'PYTXDSPB.PYDISTYP': {'business_description': 'Tax-benefit or deduction type code.',
                                   'legacy_annotation': 'Tax-benefit or deduction type code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['tax benefit type']},
             'PYTXDSPB.PYDSTXAM': {'business_description': 'Legacy tax-benefit rule parameter.',
                                   'coverage_note': 'The supplied dataset stores a constant value of 1; do not '
                                                    'interpret this as a meaningful monetary amount without '
                                                    'additional validation.',
                                   'legacy_annotation': 'Legacy tax-benefit rule parameter.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax benefit amount']},
             'PYTXDSPB.PYDSTXPR': {'business_description': 'Tax-benefit percentage parameter.',
                                   'legacy_annotation': 'Tax-benefit percentage parameter.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax benefit percentage'],
                                   'unit': 'percent'},
             'PYTXDSPB.PYEFFDTE': {'business_description': 'Start date of this employee or designation tax override.',
                                   'legacy_annotation': 'Start date of this employee or designation tax override.',
                                   'semantic_role': 'date',
                                   'synonyms': ['effective date'],
                                   'temporal_role': 'effective_from'},
             'PYTXDSPB.PYEMPCDE': {'business_description': 'Employee identifier.',
                                   'legacy_annotation': 'Employee identifier.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYTXDSPB.PYEXPDTE': {'business_description': 'End date of this employee or designation tax override.',
                                   'legacy_annotation': 'End date of this employee or designation tax override.',
                                   'semantic_role': 'date',
                                   'synonyms': ['expiry date'],
                                   'temporal_role': 'effective_to'},
             'PYTXDSPB.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXEMHS.MINBLFLG': {'business_description': 'Minimum balance flag, Minimum Balance Flag.',
                                   'legacy_annotation': 'Minimum balance flag, Minimum Balance Flag. Declared but '
                                                        "almost entirely unused — populated ('N') on only 102 of "
                                                        "26,654 rows, DEFAULT 'N' per the DDL"},
             'PYTXEMHS.OPRSTAMP': {'business_description': 'Created-by operator, audit operator, Operator Stamp .',
                                   'legacy_annotation': 'Created-by operator, audit operator, Operator Stamp . E.g., '
                                                        'operator code that created/processed this ledger row',
                                   'semantic_role': 'audit'},
             'PYTXEMHS.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': "Company Code. Usually '200'.",
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXEMHS.PYEMPCDE': {'business_description': 'Employee ID/code.',
                                   'legacy_annotation': 'Employee ID/code.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYTXEMHS.PYREBTAM': {'business_description': 'Tax rebate amount, Rebate Amount .',
                                   'extended_annotation': 'Tax rebate amount, Rebate Amount . E.g., genuinely '
                                                          'varied, not masked — 387 distinct values, up to '
                                                          '3,000,000, populated on 99.5% of rows with a high mean '
                                                          '(~1.4M). The magnitude is large relative to typical '
                                                          'monthly tax figures elsewhere in this column set — '
                                                          'possibly a cumulative annual rebate-eligible investment '
                                                          'figure (common under Bangladesh tax law for large '
                                                          'investment-based rebates) rather than a small per-month '
                                                          'adjustment.',
                                   'legacy_annotation': 'Tax rebate amount, Rebate Amount . E.g., genuinely varied, '
                                                        'not masked — 387 distinct values, up to 3,000,000, '
                                                        'populated on 99.5% of rows with a high mean (~1.4M). The '
                                                        'magnitude is large relative to typical monthly tax figures '
                                                        'elsewhere in this column set — possibly a cumulative annual '
                                                        'rebate-eligible investment figure (common under Bangladesh '
                                                        'tax law for large investment-based rebates) rather than a '
                                                        'small per-month adjustment.'},
             'PYTXEMHS.PYTAXBAL': {'business_description': 'Tax balance, outstanding tax, running tax balance, Tax '
                                                           'Balance.',
                                   'legacy_annotation': 'Tax balance, outstanding tax, running tax balance, Tax '
                                                        'Balance. E.g., ranges from BDT -1,676,470 (overpaid/credit '
                                                        'balance) to BDT 921,116 (amount owed), mean slightly '
                                                        'negative overall.'},
             'PYTXEMHS.PYTAXMON': {'business_description': 'Tax month, Tax Month .',
                                   'legacy_annotation': 'Tax month, Tax Month . E.g., numeric month 1–12, fairly '
                                                        'evenly distributed across the year.'},
             'PYTXEMHS.PYTAXSTS': {'business_description': 'Tax status, Tax Status .',
                                   'legacy_annotation': "Tax status, Tax Status . E.g., 'Y', 'N', 'P' ( likely "
                                                        '"Pending" or "Processing")'},
             'PYTXEMHS.PYTAXYAR': {'business_description': 'Tax Year .',
                                   'legacy_annotation': 'Tax Year . E.g., 4-digit calendar year.'},
             'PYTXEMHS.PYTXACAM': {'business_description': 'Tax accumulated amount, Accumulated Tax.',
                                   'legacy_annotation': 'Tax accumulated amount, Accumulated Tax. E.g., genuinely '
                                                        'varied, not masked — 1,095 distinct values, up to BDT '
                                                        '1,688,470 (a running cumulative figure, consistent with the '
                                                        'large range).'},
             'PYTXEMHS.PYTXBKDT': {'business_description': 'Tax book date, bank date, Book Date .',
                                   'legacy_annotation': 'Tax book date, bank date, Book Date . E.g., only 12 rows '
                                                        'populated — very sparse, likely a bank-reconciliation date '
                                                        'used rarely.'},
             'PYTXEMHS.PYTXDRAM': {'business_description': 'Tax due amount, Tax Due Amount (e.g., BDT 0 to 50,000).',
                                   'legacy_annotation': 'Tax due amount, Tax Due Amount (e.g., BDT 0 to 50,000).'},
             'PYTXEMHS.PYTXPYAM': {'business_description': 'Tax paid amount, Tax Payment Amount .',
                                   'legacy_annotation': 'Tax paid amount, Tax Payment Amount . E.g., BDT 0 to '
                                                        '50,000.'},
             'PYTXEMHS.PYTXPYDT': {'business_description': 'Tax payment date, Payment Date .',
                                   'legacy_annotation': 'Tax payment date, Payment Date . E.g., only 184 of 26,654 '
                                                        'rows populated — sparse.'},
             'PYTXEMHS.TIMSTAMP': {'business_description': 'Creation timestamp, audit timestamp, Timestamp .',
                                   'legacy_annotation': 'Creation timestamp, audit timestamp, Timestamp . E.g., the '
                                                        'date/time this row was created/processed.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXPMTR.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXPMTR.PYOSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTXPMTR.PYTSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXPMTR.S_TAXMON': {'business_description': 'Tax month represented by the remittance record.',
                                   'legacy_annotation': 'Tax month represented by the remittance record.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['tax month'],
                                   'unit': 'month'},
             'PYTXPMTR.S_TAXYAR': {'business_description': 'Tax year represented by the remittance record.',
                                   'legacy_annotation': 'Tax year represented by the remittance record.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['tax year'],
                                   'unit': 'year'},
             'PYTXPMTR.TXBNSFLG': {},
             'PYTXPMTR.TXPAYMDT': {'business_description': 'Date of the tax payment or remittance record.',
                                   'legacy_annotation': 'Date of the tax payment or remittance record.',
                                   'semantic_role': 'date',
                                   'synonyms': ['tax payment date'],
                                   'temporal_role': 'event_date'},
             'PYTXPMTR.TXPDAMNT': {'business_description': 'Recorded tax remittance or payment amount.',
                                   'coverage_note': 'All supplied populated records currently carry zero payment '
                                                    'amount; do not present this as a reliable real remittance total '
                                                    'without validating live data.',
                                   'legacy_annotation': 'Recorded tax remittance or payment amount.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax payment amount', 'tax remittance amount'],
                                   'unit': 'BDT'},
             'PYTXPMTR.TXPDREMK': {},
             'PYTXPMTR.TXPINVNO': {},
             'PYTXPMTR.TXPREFNO': {},
             'PYTXREBT.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTXREBT.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXREBT.PYEFFDTE': {'business_description': 'Start or end date of the tax rebate rule period.',
                                   'legacy_annotation': 'Start or end date of the tax rebate rule period.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'effective_from'},
             'PYTXREBT.PYEXPDTE': {'business_description': 'End date of the tax rebate rule period.',
                                   'legacy_annotation': 'End date of the tax rebate rule period.',
                                   'semantic_role': 'date',
                                   'temporal_role': 'effective_to'},
             'PYTXREBT.PYINVPER': {'business_description': 'Investment percentage used by the rebate rule.',
                                   'legacy_annotation': 'Investment percentage used by the rebate rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['investment percentage'],
                                   'unit': 'percent'},
             'PYTXREBT.PYMAXINV': {'business_description': 'Maximum investment amount recognized by the rebate rule.',
                                   'legacy_annotation': 'Maximum investment amount recognized by the rebate rule.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['maximum investment'],
                                   'unit': 'BDT'},
             'PYTXREBT.PYMAXREB': {'business_description': 'Maximum tax rebate amount.',
                                   'legacy_annotation': 'Maximum tax rebate amount.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['maximum rebate'],
                                   'unit': 'BDT'},
             'PYTXREBT.PYMININV': {},
             'PYTXREBT.PYMINREB': {},
             'PYTXREBT.PYREBPER': {'business_description': 'Tax rebate percentage.',
                                   'legacy_annotation': 'Tax rebate percentage.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['rebate percentage'],
                                   'unit': 'percent'},
             'PYTXREBT.PYSTATUS': {},
             'PYTXREBT.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYTXSLST.ACTSTATUS': {},
             'PYTXSLST.OPRSTAMP': {'business_description': 'Operator, process or source that created, posted or last '
                                                           'changed the row.',
                                   'legacy_annotation': 'Operator, process or source that created, posted or last '
                                                        'changed the row.',
                                   'semantic_role': 'audit'},
             'PYTXSLST.PYCOMCDE': {'business_description': 'Company or legal-entity identifier for this record.',
                                   'legacy_annotation': 'Company or legal-entity identifier for this record.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYTXSLST.PYEFFDTE': {'business_description': 'Start date of the period for which this tax slab is '
                                                           'valid.',
                                   'legacy_annotation': 'Start date of the period for which this tax slab is valid.',
                                   'semantic_role': 'date',
                                   'synonyms': ['effective date'],
                                   'temporal_role': 'effective_from'},
             'PYTXSLST.PYEXPDTE': {'business_description': 'End date of the period for which this tax slab is valid.',
                                   'legacy_annotation': 'End date of the period for which this tax slab is valid.',
                                   'semantic_role': 'date',
                                   'synonyms': ['expiry date'],
                                   'temporal_role': 'effective_to'},
             'PYTXSLST.PYLWERSL': {'business_description': 'Lower taxable-income boundary of the tax slab.',
                                   'legacy_annotation': 'Lower taxable-income boundary of the tax slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['lower tax slab', 'minimum taxable income'],
                                   'unit': 'BDT'},
             'PYTXSLST.PYSERIAL': {'business_description': 'Tax-slab sequence or order.',
                                   'legacy_annotation': 'Tax-slab sequence or order.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['tax slab sequence']},
             'PYTXSLST.PYSLPPER': {'business_description': 'Income-tax percentage applied to this slab.',
                                   'legacy_annotation': 'Income-tax percentage applied to this slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax rate', 'tax percentage'],
                                   'unit': 'percent'},
             'PYTXSLST.PYTAXAGE': {'business_description': 'Age threshold or criterion associated with the slab.',
                                   'legacy_annotation': 'Age threshold or criterion associated with the slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['tax age threshold'],
                                   'unit': 'years'},
             'PYTXSLST.PYTAXSEX': {'business_description': 'Sex or taxpayer-category criterion used by the tax slab.',
                                   'legacy_annotation': 'Sex or taxpayer-category criterion used by the tax slab.',
                                   'semantic_role': 'dimension',
                                   'synonyms': ['taxpayer sex', 'tax category']},
             'PYTXSLST.PYUPERSL': {'business_description': 'Upper taxable-income boundary of the tax slab.',
                                   'legacy_annotation': 'Upper taxable-income boundary of the tax slab.',
                                   'semantic_role': 'measure',
                                   'synonyms': ['upper tax slab', 'maximum taxable income'],
                                   'unit': 'BDT'},
             'PYTXSLST.TIMSTAMP': {'business_description': 'Audit timestamp for creation, posting or last update of '
                                                           'the row.',
                                   'legacy_annotation': 'Audit timestamp for creation, posting or last update of the '
                                                        'row.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYVRTRNS.PYAMOUNT': {'business_description': 'Adjustment amount, correction amount, posted amount, '
                                                           'Posted Amount .',
                                   'legacy_annotation': 'Adjustment amount, correction amount, posted amount, Posted '
                                                        'Amount . E.g., constant 1 across all 5,925 rows — MASKED in '
                                                        'this export, consistent with every other payroll-amount '
                                                        'column in this schema.'},
             'PYVRTRNS.PYCOMCDE': {'business_description': 'Company Code.',
                                   'legacy_annotation': 'Company Code.',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYVRTRNS.PYCSTCDE': {'business_description': 'Cost center, department cost code, Cost Center Code .',
                                   'legacy_annotation': 'Cost center, department cost code, Cost Center Code . E.g., '
                                                        'same company-wide cost-center convention seen throughout '
                                                        'this schema.'},
             'PYVRTRNS.PYDATETO': {'business_description': 'Adjustment period end date, to date, Period To Date .',
                                   'legacy_annotation': 'Adjustment period end date, to date, Period To Date . E.g., '
                                                        'populated on 40% of rows, marking the end of the period '
                                                        'this correction covers.'},
             'PYVRTRNS.PYEMPCDE': {'business_description': 'Employee Code/ID.',
                                   'legacy_annotation': 'Employee Code/ID.',
                                   'semantic_role': 'identifier',
                                   'synonyms': ['employee code', 'employee ID', 'staff code', 'personnel number']},
             'PYVRTRNS.PYFRMDTE': {'business_description': 'Adjustment period start date, from date, Period From '
                                                           'Date .',
                                   'legacy_annotation': 'Adjustment period start date, from date, Period From Date . '
                                                        'E.g., populated on 40% of rows, marking the start of the '
                                                        'period this correction covers.'},
             'PYVRTRNS.PYNARATN': {'business_description': 'Adjustment narrative, correction reason, explanation '
                                                           'note, Narration .',
                                   'extended_annotation': 'Adjustment narrative, correction reason, explanation '
                                                          'note, Narration . E.g., genuine, rich free text '
                                                          'explaining the reason for the manual adjustment — "SALARY '
                                                          'FOR 3 DAYS OF APR-10", "PREVIOUS MONTH SALARY '
                                                          '(OCT=984,NOV=2000)", "SEVEN DAYS SALARY FOR AUGUST 2009". '
                                                          'This is the most informative column in the table and the '
                                                          'clearest evidence of its ad-hoc-correction purpose.',
                                   'legacy_annotation': 'Adjustment narrative, correction reason, explanation note, '
                                                        'Narration . E.g., genuine, rich free text explaining the '
                                                        'reason for the manual adjustment — "SALARY FOR 3 DAYS OF '
                                                        'APR-10", "PREVIOUS MONTH SALARY (OCT=984,NOV=2000)", "SEVEN '
                                                        'DAYS SALARY FOR AUGUST 2009". This is the most informative '
                                                        'column in the table and the clearest evidence of its '
                                                        'ad-hoc-correction purpose.'},
             'PYVRTRNS.PYOSTAMP': {'business_description': 'Posted-by operator, creating user, audit operator, '
                                                           'Operator Stamp .',
                                   'legacy_annotation': 'Posted-by operator, creating user, audit operator, Operator '
                                                        'Stamp . E.g., operator code that created this adjustment '
                                                        'entry.',
                                   'semantic_role': 'audit'},
             'PYVRTRNS.PYPERCNT': {'business_description': 'Percentage, adjustment percent, Percentage.',
                                   'legacy_annotation': 'Percentage, adjustment percent, Percentage. Declared but '
                                                        'unused, usually null.'},
             'PYVRTRNS.PYPRCMTH': {'business_description': 'Pay month, salary month, processing month, Payroll '
                                                           'Processing Month .',
                                   'legacy_annotation': 'Pay month, salary month, processing month, Payroll '
                                                        'Processing Month . E.g., numeric value 1–12.'},
             'PYVRTRNS.PYPRCYER': {'business_description': 'Pay year, salary year, processing year, Payroll '
                                                           'Processing Year .',
                                   'legacy_annotation': 'Pay year, salary year, processing year, Payroll Processing '
                                                        'Year . E.g., 4-digit year.'},
             'PYVRTRNS.PYPRFLAG': {'business_description': 'Processed flag, finalized flag, Processed Flag .',
                                   'legacy_annotation': "Processed flag, finalized flag, Processed Flag . E.g., 'Y' "
                                                        "(94%), 'N' (1.8%, genuinely unprocessed rows exist), 3.9% "
                                                        'null.'},
             'PYVRTRNS.PYREFERN': {'business_description': 'Reference note, secondary remark, Reference Number .',
                                   'extended_annotation': 'Reference note, secondary remark, Reference Number . '
                                                          'E.g., in this table repurposed as a secondary free-text '
                                                          'note rather than a structured reference number — observed '
                                                          'values include "COMPANY 60, EMPLOYEE 100", "PF HAS BEEN '
                                                          'DEDUCTING DURING PROBATION", and even a bare employee '
                                                          'name ("IQBAL HOSSAIN"). Do not expect a consistent '
                                                          'structured format here, unlike PYSUMATN_LOG.PYREFERN.',
                                   'legacy_annotation': 'Reference note, secondary remark, Reference Number . E.g., '
                                                        'in this table repurposed as a secondary free-text note '
                                                        'rather than a structured reference number — observed values '
                                                        'include "COMPANY 60, EMPLOYEE 100", "PF HAS BEEN DEDUCTING '
                                                        'DURING PROBATION", and even a bare employee name ("IQBAL '
                                                        'HOSSAIN"). Do not expect a consistent structured format '
                                                        'here, unlike PYSUMATN_LOG.PYREFERN.'},
             'PYVRTRNS.PYTRNCDE': {'business_description': 'Transaction reference code, Transaction Code.',
                                   'legacy_annotation': 'Transaction reference code, Transaction Code. Declared but '
                                                        'unused, usually null.'},
             'PYVRTRNS.PYTSTAMP': {'business_description': 'Posting timestamp, creation timestamp, audit timestamp, '
                                                           'Timestamp .',
                                   'legacy_annotation': 'Posting timestamp, creation timestamp, audit timestamp, '
                                                        'Timestamp . E.g., the date/time this row was created.',
                                   'semantic_role': 'audit',
                                   'temporal_role': 'audit_timestamp'},
             'PYVRTRNS.PYTYPCDE': {'business_description': 'Earning code, deduction code, pay component code, '
                                                           'Payroll Component Type Code .',
                                   'extended_annotation': 'Earning code, deduction code, pay component code, Payroll '
                                                          'Component Type Code . E.g., DD090 (64%), DD052 (19%), '
                                                          'DD097 (3.5%), ER050 (1.8%), DD009, ER016, DD014, DD013, '
                                                          'DD095, ER881 — mostly deduction-side corrections '
                                                          '(DD-prefixed, 93% of rows) rather than earning-side. '
                                                          "Composite code → PYCODMAS PYHDRCDE='ER'/'DD'.",
                                   'legacy_annotation': 'Earning code, deduction code, pay component code, Payroll '
                                                        'Component Type Code . E.g., DD090 (64%), DD052 (19%), DD097 '
                                                        '(3.5%), ER050 (1.8%), DD009, ER016, DD014, DD013, DD095, '
                                                        'ER881 — mostly deduction-side corrections (DD-prefixed, 93% '
                                                        'of rows) rather than earning-side. Composite code → '
                                                        "PYCODMAS PYHDRCDE='ER'/'DD'."},
             'PYVRTRNS.PYWHOURS': {'business_description': 'Work hours, proration hours, Working Hours .',
                                   'legacy_annotation': 'Work hours, proration hours, Working Hours . E.g., '
                                                        'populated on 45% of rows, likely a proration basis for '
                                                        'partial-period salary corrections (matching the '
                                                        'PYCSTALL.PYWHOURS role rather than literal hours).'},
             'PYWKNMAS.CREATEBY': {'business_description': 'Name of the employee who created the weekend schedule.',
                                   'legacy_annotation': 'Name of the employee who created the weekend schedule.'},
             'PYWKNMAS.CREATEDT': {'business_description': 'Date of when the weekend schedule was created.',
                                   'legacy_annotation': 'Date of when the  weekend schedule was created.'},
             'PYWKNMAS.EFFDTFROM': {'business_description': 'Date range this weekend rule is in effect from.',
                                    'legacy_annotation': 'Date range this weekend rule is in effect from.'},
             'PYWKNMAS.EFFDTTO': {'business_description': 'Date range this weekend rule is in effect to.',
                                  'legacy_annotation': 'Date range this weekend rule is in effect to.'},
             'PYWKNMAS.PYCOMCDE': {'business_description': 'Company code.',
                                   'legacy_annotation': 'Company code. Joins to PYEMPMAS.PYCOMCDE',
                                   'semantic_role': 'code',
                                   'synonyms': ['company code', 'entity code']},
             'PYWKNMAS.PYWEEKEND': {'business_description': 'The day-of-week name that is a weekly off (e.g.',
                                    'legacy_annotation': 'The day-of-week name that is a weekly off (e.g. FRIDAY, '
                                                         'SATURDAY), stored as free text, uppercase, matching '
                                                         "TO_CHAR(date,'FMDAY') in Oracle for join purposes."},
             'PYWKNMAS.STATUS': {'business_description': "'A' = active rule.",
                                 'legacy_annotation': "'A' = active rule. Filter on this to avoid picking up a "
                                                      'superseded/inactive weekend definition.'},
             'PYWKNMAS.UPDATEBT': {'business_description': 'Who last updated the weekend schedule.',
                                   'legacy_annotation': 'Who last updated the weekend schedule.'},
             'PYWKNMAS.UPDATEDT': {'business_description': 'Date of when the weekend schedule was updated.',
                                   'legacy_annotation': 'Date of when the  weekend schedule was updated.'}},
 'format': 'insightx.orbhrm-hierarchical-annotation-catalog',
 'format_version': 2,
 'manual_relationships': [['PYEMPMAS',
                           'PYCATCDE',
                           'PYCODMAS',
                           'PYSOFCDE',
                           'many-to-one',
                           "PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.PYCATCDE AND PYCODMAS.PYHDRCDE = 'CT'\n"
                           "NOTE: PYCODMAS rows use PYCOMCDE = '999' while PYEMPMAS uses '200' — never equate "
                           'PYCOMCDE across this join.'],
                          ['PYEMPMAS',
                           'PYDESCDE',
                           'PYCODMAS',
                           'PYSOFCDE',
                           'many-to-one',
                           "PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.PYDESCDE AND PYCODMAS.PYHDRCDE = 'DG'\n"
                           "NOTE: PYCODMAS rows use PYCOMCDE = '999' while PYEMPMAS uses '200' — never equate "
                           'PYCOMCDE across this join.'],
                          ['PYEMPMAS',
                           'PYDIVCDE',
                           'PYCODMAS',
                           'PYSOFCDE',
                           'many-to-one',
                           "PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.PYDIVCDE AND PYCODMAS.PYHDRCDE = 'DV'\n"
                           "NOTE: PYCODMAS rows use PYCOMCDE = '999' while PYEMPMAS uses '200' — never equate "
                           'PYCOMCDE across this join.'],
                          ['PYEMPMAS',
                           'PYGRDCDE',
                           'PYCODMAS',
                           'PYSOFCDE',
                           'many-to-one',
                           "PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.PYGRDCDE AND PYCODMAS.PYHDRCDE = 'GR'\n"
                           "NOTE: PYCODMAS rows use PYCOMCDE = '999' while PYEMPMAS uses '200' — never equate "
                           'PYCOMCDE across this join.'],
                          ['ABSENT_APPROVAL_APPLICATION',
                           'EMPLOYEE_CODE',
                           'PYEMPMAS',
                           'PYEMPCDE',
                           'many-to-one',
                           'ABSENT_APPROVAL_APPLICATION.COMPANY_CODE = PYEMPMAS.PYCOMCDE AND '
                           'ABSENT_APPROVAL_APPLICATION.EMPLOYEE_CODE = PYEMPMAS.PYEMPCDE'],
                          ['PYATNYER',
                           'PYEMPCDE',
                           'PYEMPMAS',
                           'PYEMPCDE',
                           'many-to-one',
                           'PYATNYER.PYCOMCDE = PYEMPMAS.PYCOMCDE AND PYATNYER.PYEMPCDE = PYEMPMAS.PYEMPCDE'],
                          ['PYLEVMST',
                           'PYEMPCDE',
                           'PYEMPMAS',
                           'PYEMPCDE',
                           'many-to-one',
                           'PYLEVMST.PYCOMCDE = PYEMPMAS.PYCOMCDE AND PYLEVMST.PYEMPCDE = PYEMPMAS.PYEMPCDE'],
                          ['PYGRWHDR',
                           'PYEMPCDE',
                           'PYEMPMAS',
                           'PYEMPCDE',
                           'many-to-one',
                           'PYGRWHDR.PYCOMCDE = PYEMPMAS.PYCOMCDE AND PYGRWHDR.PYEMPCDE = PYEMPMAS.PYEMPCDE'],
                          ['PYEXTCUR',
                           'EMPLCODE',
                           'PYEMPMAS',
                           'PYEMPCDE',
                           'many-to-one',
                           'PYEXTCUR.COMPCODE = PYEMPMAS.PYCOMCDE AND PYEXTCUR.EMPLCODE = PYEMPMAS.PYEMPCDE'],
                          ['PYACSLOG',
                           'EMPLCODE',
                           'PYEMPMAS',
                           'PYEMPCDE',
                           'many-to-one',
                           'SUBSTR(PYACSLOG.EMPLCODE, 1, 6) = PYEMPMAS.PYEMPCDE AND PYACSLOG.COMPCODE = '
                           'PYEMPMAS.PYCOMCDE\n'
                           'NOTE: PYACSLOG.EMPLCODE is the employee code right-padded to 15 characters.']],
 'review_required_columns': ['PYACSUSR.AUTHTYPE',
                             'PYACSUSR.EMPLDEPT',
                             'PYACSUSR.EMPLDESC',
                             'PYACSUSR.EMPLNAME',
                             'PYACSUSR.EMPLNUMB',
                             'PYACSUSR.PRIVILCD',
                             'PYACSUSR.PYEXPDTE',
                             'PYACSUSR.PYGRUPID',
                             'PYACSUSR.PYREGDTE',
                             'PYADDMAS.ADDRTYPE',
                             'PYASBECL.DISBRSAL',
                             'PYASBECL.DISBRSPF',
                             'PYASBECL.PYMAXPRD',
                             'PYASBECL.PYMINPRD',
                             'PYASBECL.RCSTATUS',
                             'PYATNYER.PYINTIME',
                             'PYATNYER.PYOUTTIM',
                             'PYBNSDTL.PYBNSCDE',
                             'PYCODMAS.PYAMOUNT',
                             'PYCODMAS.PYAPPFLG',
                             'PYCODMAS.PYASBFLG',
                             'PYCODMAS.PYERINCL',
                             'PYCODMAS.PYHEADER',
                             'PYCODMAS.PYOTALIM',
                             'PYCODMAS.PYPRONPS',
                             'PYCODMAS.PYPRORTD',
                             'PYCODMAS.PYYRLATN',
                             'PYCSTALL.PYCATCDE',
                             'PYCSTALL.PYCOMCDE',
                             'PYCSTALL.PYOSTAMP',
                             'PYCSTALL.PYTYPCDE',
                             'PYEMPMAS.NAIRPORT',
                             'PYEMPMAS.NATATBIR',
                             'PYEMPMAS.PONUMBER',
                             'PYEMPMAS.PREVSERV',
                             'PYEMPMAS.PYDLYRTE',
                             'PYEMPMAS.PYDSTCDE',
                             'PYEMPMAS.PYEIMAGE',
                             'PYEMPMAS.PYEMPFLN',
                             'PYEMPMAS.PYFLYPSG',
                             'PYEMPMAS.PYFRDMDT',
                             'PYEMPMAS.PYFREDOM',
                             'PYEMPMAS.PYHRSRTE',
                             'PYEMPMAS.PYJONRNK',
                             'PYEMPMAS.PYKLKFLG',
                             'PYEMPMAS.PYLIABFL',
                             'PYEMPMAS.PYPERCNT',
                             'PYEMPMAS.PYPRINFG',
                             'PYEMPMAS.PYPSGCDE',
                             'PYEMPMAS.PYREMARK',
                             'PYEMPMAS.PYRUTCDE',
                             'PYEMPMAS.PYSCQFLG',
                             'PYEMPMAS.PYSCQTYP',
                             'PYEMPMAS.PYSECCOD',
                             'PYEMPMAS.PYSOCDTE',
                             'PYEMPMAS.PYTECHFG',
                             'PYEMPMAS.PYTICKET',
                             'PYEMPMAS.PYTINNUM',
                             'PYEMPMAS.PYTKTCDE',
                             'PYEMPMAS.PYTOTPSG',
                             'PYEMPMAS.PYVISSTS',
                             'PYEMPMAS.PYYTDSCH',
                             'PYEMPMAS.REMARKS1',
                             'PYEMPMAS.REMARKS2',
                             'PYEMPMAS.REPLFLAG',
                             'PYERINCL.LOSPAYFL',
                             'PYERINCL.PYCATCDE',
                             'PYERINCL.PYERNCDE',
                             'PYERINCL.PYHDRCDE',
                             'PYERINCL.PYPERCEN',
                             'PYERINCL.PYPERCN1',
                             'PYERINCL.PYSOFCDE',
                             'PYERRLOG.PYERDDCD',
                             'PYEXTCUR.LISTNFLG',
                             'PYEXTCUR.READFLAG',
                             'PYEXTCUR.SPEAKFLG',
                             'PYEXTCUR.WRITEFLG',
                             'PYFNDPRF.EARNCODE',
                             'PYFNDPRF.RCSTATUS',
                             'PYGRWDTL.PYDOCTYP',
                             'PYGRWHDR.PROCESED',
                             'PYGRWHDR.PYARRDTE',
                             'PYGRWHDR.PYDGSDTE',
                             'PYGRWHDR.PYDOCTYP',
                             'PYGRWHDR.PYDUEDTE',
                             'PYGRWHDR.PYINDUDT',
                             'PYGRWHDR.PYNEWALR',
                             'PYGRWHDR.PYNEWETY',
                             'PYGRWHDR.PYNEWFPS',
                             'PYGRWHDR.PYNEWPSG',
                             'PYGRWHDR.PYNEWTCK',
                             'PYGRWHDR.PYNOOFDY',
                             'PYGRWHDR.PYNOTIME',
                             'PYGRWHDR.PYOLDALR',
                             'PYGRWHDR.PYOLDETY',
                             'PYGRWHDR.PYOLDFPS',
                             'PYGRWHDR.PYOLDPSG',
                             'PYGRWHDR.PYOLDTCK',
                             'PYGRWHDR.PYRLSDTE',
                             'PYGRWHDR.PYRTDNON',
                             'PYGRWHDR.PYSPLFLG',
                             'PYHEDASN.PYASNSRL',
                             'PYHEDASN.PYGRPTYP',
                             'PYHEDASN.PYSELTYP',
                             'PYHEDDIF.PYEMPCDE',
                             'PYLATDTL.PYATNFLG',
                             'PYLATDTL.PYTOTLAT',
                             'PYLEVAPR.PYAVILFL',
                             'PYLEVDEF.PYEFFLEV',
                             'PYLEVDEF.PYRTDNON',
                             'PYLEVDTL.PYAPRDBY',
                             'PYLEVDTL.PYDEPCDE',
                             'PYLEVDTL.PYFRGNFL',
                             'PYLEVDTL.PYLEVSTS',
                             'PYLEVSTP.PYBRNTYP',
                             'PYLFADTL.PYLEVSTS',
                             'PYLFADTL.SWAPCOL',
                             'PYLFADUE.PYLEVEDT',
                             'PYLFADUE.PYLEVSDT',
                             'PYLFADUE.TAKETIME',
                             'PYLFAMPR.REMARKS',
                             'PYLONADV.PYGRCPRD',
                             'PYLONADV.PYLENDER',
                             'PYLONADV.PYLONWAV',
                             'PYLONADV.PYLSTINS',
                             'PYLONADV.PYPDFAMT',
                             'PYLONADV.PYWIVFLG',
                             'PYOTTRNS.PYDEPCDE',
                             'PYOTTRNS.PYSTATUS',
                             'PYPCYCLE.EMPINCPC',
                             'PYPCYCLE.MBOOKCYC',
                             'PYPCYCLE.MBOOKFLG',
                             'PYPCYCLE.PYATNFLG',
                             'PYPCYCLE.PYEXTFLG',
                             'PYPCYCLE.PYFNLCNT',
                             'PYPCYCLE.PYINTFEN',
                             'PYPCYCLE.PYINTFST',
                             'PYPCYCLE.PYPYFNAM',
                             'PYPCYCLE.PYPYTRAM',
                             'PYPCYCLE.PYTRLCNT',
                             'PYPRFMAS.AMOUNT01',
                             'PYPRFMAS.AMOUNT02',
                             'PYPRFMAS.JOBSCORE',
                             'PYPRFMAS.PYPRFDGR',
                             'PYPROMAS.PYDURATN',
                             'PYPROMAS.PYENDPRD',
                             'PYPROMAS.PYSTRPRD',
                             'PYPROMAS.PYVALDFG',
                             'PYPSCMAS.RECDTYPE',
                             'PYSUMATN_LOG.PYSOURCE',
                             'PYSUMOTH.PYNTRIPS',
                             'PYTRNBAK.PYBRANCD',
                             'PYTRNBAK.PYDEPCDE',
                             'PYTRNBAK.PYDGSCDE',
                             'PYTRNBAK.PYEMPGRD',
                             'PYTRNBAK.PYINSRMK',
                             'PYTRNBAK.PYINTEXT',
                             'PYTRNBAK.PYMGTRMK',
                             'PYTRNBAK.PYMRTPOS',
                             'PYTXDSMS.DSRNDTYP',
                             'PYTXEMHS.PYREBTAM',
                             'PYTXEMHS.PYTAXSTS',
                             'PYTXEMHS.PYTXBKDT',
                             'PYTXPMTR.TXBNSFLG',
                             'PYTXPMTR.TXPDREMK',
                             'PYTXPMTR.TXPINVNO',
                             'PYTXPMTR.TXPREFNO',
                             'PYTXREBT.PYMININV',
                             'PYTXREBT.PYMINREB',
                             'PYTXREBT.PYSTATUS',
                             'PYTXSLST.ACTSTATUS',
                             'PYVRTRNS.PYWHOURS'],
 'tables': {'ABSENT_APPROVAL_APPLICATION': {'business_description': 'Employee absence or out-of-station approval '
                                                                    'application and workflow status.',
                                            'business_domains': ['attendance', 'workflow', 'employee'],
                                            'extended_annotation': 'Defines and manages employee absence approval '
                                                                   'applications. Manages the storage of absence '
                                                                   'applications, automate updates based on workflow '
                                                                   'status, simplify access with a synonym, and '
                                                                   'provide selected access to a third party. Date '
                                                                   'ranges from 2018 to present.',
                                            'grain': 'one absence application',
                                            'legacy_description': 'Defines and manages employee absence approval '
                                                                  'applications. Manages the storage of absence '
                                                                  'applications, automate updates based on workflow '
                                                                  'status, simplify access with a synonym, and '
                                                                  'provide selected access to a third party. Date '
                                                                  'ranges from 2018 to present.',
                                            'semantic_role': 'transaction',
                                            'synonyms': ['absence application',
                                                         'absence approval',
                                                         'outstation approval']},
            'PYACSENY': {'business_description': 'Employee full-day out-of-station or official-duty records with '
                                                 'date range and status information.',
                         'business_domains': ['attendance', 'movement', 'workflow'],
                         'extended_annotation': 'Out-of-Station Duty Application (Full-Day). This table is for '
                                                'registering out of station duty, movement and approval process for '
                                                'out of station duty. Stores approved full-day out-of-station duty '
                                                "applications — employees registering that they'll be away from the "
                                                'main office for an entire day due to client meetings, client-site '
                                                'service visits, training, software presentations, or working from '
                                                'home, with a coded reason and free-text explanation. Use this table '
                                                'for out-of-station duty records, work-from-home logs, client-site '
                                                'visit history, training/presentation absences, and full-day '
                                                'away-from-office records.',
                         'grain': 'one employee plus official-duty record',
                         'legacy_description': 'Out-of-Station Duty Application (Full-Day). This table is for '
                                               'registering out of station duty, movement and approval process for '
                                               'out of station duty. Stores approved full-day out-of-station duty '
                                               "applications — employees registering that they'll be away from the "
                                               'main office for an entire day due to client meetings, client-site '
                                               'service visits, training, software presentations, or working from '
                                               'home, with a coded reason and free-text explanation. Use this table '
                                               'for out-of-station duty records, work-from-home logs, client-site '
                                               'visit history, training/presentation absences, and full-day '
                                               'away-from-office records.',
                         'semantic_role': 'transaction',
                         'synonyms': ['outstation duty', 'official duty', 'external duty', 'absence permission']},
            'PYACSLOG': {'business_description': 'Raw biometric and access-control punch events recorded by office '
                                                 'terminals.',
                         'business_domains': ['attendance', 'access control'],
                         'extended_annotation': 'Physical Access Control / Biometric Punch Log. Stores raw punch '
                                                "events from the office's biometric access-control devices "
                                                '(fingerprint and facial-recognition terminals) at each building '
                                                'entrance — one row per punch/access attempt, capturing which '
                                                'employee, which terminal, when, and whether the authentication '
                                                'succeeded. This is the ground-truth device log that other '
                                                'attendance tables (PYATNLOG, PYATNYER, PYDLYATN) are almost '
                                                "certainly derived/summarized from, and it's also the table directly "
                                                "modified by ABSENT_APPROVAL_APPLICATION's trigger to retroactively "
                                                'waive late-arrival flags for approved outstation duty. Use this '
                                                'table for raw punch/access events, entrance/terminal-level '
                                                'attendance data, biometric authentication logs, and late-arrival '
                                                'waiver history.',
                         'grain': 'one device access or punch event',
                         'legacy_description': 'Physical Access Control / Biometric Punch Log. Stores raw punch '
                                               "events from the office's biometric access-control devices "
                                               '(fingerprint and facial-recognition terminals) at each building '
                                               'entrance — one row per punch/access attempt, capturing which '
                                               'employee, which terminal, when, and whether the authentication '
                                               'succeeded. This is the ground-truth device log that other attendance '
                                               'tables (PYATNLOG, PYATNYER, PYDLYATN) are almost certainly '
                                               "derived/summarized from, and it's also the table directly modified "
                                               "by ABSENT_APPROVAL_APPLICATION's trigger to retroactively waive "
                                               'late-arrival flags for approved outstation duty. Use this table for '
                                               'raw punch/access events, entrance/terminal-level attendance data, '
                                               'biometric authentication logs, and late-arrival waiver history.',
                         'semantic_role': 'event',
                         'synonyms': ['biometric punch',
                                      'access log',
                                      'fingerprint log',
                                      'punch log',
                                      'terminal attendance']},
            'PYACSUSR': {'business_description': 'Access-control and biometric-device enrollment information for '
                                                 'employees and users.',
                         'business_domains': ['attendance', 'access control', 'employee'],
                         'extended_annotation': 'Access Control System User Enrollment. Registers which employees '
                                                'are enrolled in the physical access-control/biometric system, with '
                                                'a privilege code, authentication type, registration date, and '
                                                'access-group ID. Use this table for "is employee X enrolled in the '
                                                'access system," access privilege level, and registration/expiry '
                                                'date questions. This table is used for access control user, '
                                                'biometric enrollment, door-access privilege, access group, security '
                                                'clearance registry.',
                         'grain': 'one device user or enrollment',
                         'legacy_description': 'Access Control System User Enrollment. Registers which employees are '
                                               'enrolled in the physical access-control/biometric system, with a '
                                               'privilege code, authentication type, registration date, and '
                                               'access-group ID. Use this table for "is employee X enrolled in the '
                                               'access system," access privilege level, and registration/expiry date '
                                               'questions. This table is used for access control user, biometric '
                                               'enrollment, door-access privilege, access group, security clearance '
                                               'registry.',
                         'semantic_role': 'master',
                         'synonyms': ['biometric user', 'access-control user', 'device enrollment']},
            'PYADDMAS': {'business_description': 'Employee and dependent address and contact records by address '
                                                 'type.',
                         'business_domains': ['employee', 'contact', 'profile'],
                         'extended_annotation': 'The Employee Address/Contact Master, with two address records per '
                                                'employee (present and permanent address). Use this table for '
                                                'employee address lookups, home city/postal code, and '
                                                'country-of-residence questions.',
                         'grain': 'one employee or dependent plus address type',
                         'legacy_description': 'The Employee Address/Contact Master, with two address records per '
                                               'employee (present and permanent address). Use this table for '
                                               'employee address lookups, home city/postal code, and '
                                               'country-of-residence questions.',
                         'semantic_role': 'detail',
                         'synonyms': ['employee address', 'staff address', 'contact address', 'dependent address']},
            'PYASBECL': {'business_description': 'Configuration for after-service benefits including gratuity and '
                                                 'provident-fund eligibility, service-duration slabs, contribution '
                                                 'percentages and payout multipliers.',
                         'business_domains': ['benefits', 'gratuity', 'provident fund', 'payroll'],
                         'display_label_column': 'PYCLSDES',
                         'grain': 'one benefit class plus service slab and payroll component',
                         'legacy_description': 'Configuration for after-service benefits including gratuity and '
                                               'provident-fund eligibility, service-duration slabs, contribution '
                                               'percentages and payout multipliers.',
                         'semantic_role': 'configuration',
                         'synonyms': ['after-service benefit',
                                      'gratuity eligibility',
                                      'provident fund eligibility',
                                      'retirement benefit rule']},
            'PYATNLOG': {'business_description': 'Historical and denormalized daily attendance reporting extract, '
                                                 'primarily representing older attendance data rather than the '
                                                 'current source.',
                         'business_domains': ['attendance', 'history'],
                         'extended_annotation': 'Use PYATNYER for authoritative modern daily attendance unless a '
                                                'historical reporting use case specifically requires this table.\n'
                                                '\n'
                                                'Employee Payroll Attendance Log (Denormalized, 2017). Stores a '
                                                'payroll-period attendance summary for each employee — one row per '
                                                'employee per calendar day for the year 2017 — denormalized with the '
                                                "employee's name, division, designation, and grade repeated on every "
                                                'row rather than joined from PYEMPMAS. This is a reporting/extract '
                                                'table meant to back a printed "Attendance Summary," not a '
                                                'normalized transactional or organizational-directory table. Data is '
                                                "ERA InfoTech's own internal staff attendance (company code '200'), "
                                                "not a banking client's. Use this table for daily attendance "
                                                'records, late/early-departure flags, overtime hours, and '
                                                'worked-hours history for calendar year 2017 only. DOES NOT CONTAIN '
                                                'ORGANIZATIONAL REPORTING-LINE, MANAGEMENT, OR HEADSHIP DATA. This '
                                                'table has no column representing "who manages this division," "who '
                                                'is the department head," or any supervisor/reports-to relationship. '
                                                'PYDIVDES, PYDESDES, and PYGRDDES are free-text descriptive labels '
                                                'copied onto each attendance row for display purposes only — they '
                                                "identify what division/designation/grade the row's employee belongs "
                                                'to, not who leads that unit. Do not answer "who is the head/manager '
                                                'of division X" from this table, and do not infer headship by '
                                                'picking the row with the lowest PYAMOUNT (seniority rank) within a '
                                                'division — a low rank number means a senior designation, not a '
                                                'formally appointed manager. If asked "who is the head of X," the '
                                                'correct response is that this schema does not contain '
                                                'organizational-headship data, not a best-guess answer synthesized '
                                                'from seniority rank or any other proxy. (No table found anywhere in '
                                                'this schema — including PYEMPMAS — has a '
                                                'supervisor/manager/reports-to column as of this annotation pass.). '
                                                'Distinct from `PYATNYER`/`PYDLYATN`: those are the current, '
                                                'actively-maintained daily attendance tables (2015–2025).',
                         'grain': 'one employee plus date',
                         'legacy_description': 'Employee Payroll Attendance Log (Denormalized, 2017). Stores a '
                                               'payroll-period attendance summary for each employee — one row per '
                                               'employee per calendar day for the year 2017 — denormalized with the '
                                               "employee's name, division, designation, and grade repeated on every "
                                               'row rather than joined from PYEMPMAS. This is a reporting/extract '
                                               'table meant to back a printed "Attendance Summary," not a normalized '
                                               'transactional or organizational-directory table. Data is ERA '
                                               "InfoTech's own internal staff attendance (company code '200'), not a "
                                               "banking client's. Use this table for daily attendance records, "
                                               'late/early-departure flags, overtime hours, and worked-hours history '
                                               'for calendar year 2017 only. DOES NOT CONTAIN ORGANIZATIONAL '
                                               'REPORTING-LINE, MANAGEMENT, OR HEADSHIP DATA. This table has no '
                                               'column representing "who manages this division," "who is the '
                                               'department head," or any supervisor/reports-to relationship. '
                                               'PYDIVDES, PYDESDES, and PYGRDDES are free-text descriptive labels '
                                               'copied onto each attendance row for display purposes only — they '
                                               "identify what division/designation/grade the row's employee belongs "
                                               'to, not who leads that unit. Do not answer "who is the head/manager '
                                               'of division X" from this table, and do not infer headship by picking '
                                               'the row with the lowest PYAMOUNT (seniority rank) within a division '
                                               '— a low rank number means a senior designation, not a formally '
                                               'appointed manager. If asked "who is the head of X," the correct '
                                               'response is that this schema does not contain '
                                               'organizational-headship data, not a best-guess answer synthesized '
                                               'from seniority rank or any other proxy. (No table found anywhere in '
                                               'this schema — including PYEMPMAS — has a '
                                               'supervisor/manager/reports-to column as of this annotation pass.). '
                                               'Distinct from `PYATNYER`/`PYDLYATN`: those are the current, '
                                               'actively-maintained daily attendance tables (2015–2025).',
                         'semantic_role': 'history',
                         'synonyms': ['historical attendance', 'attendance extract', 'legacy attendance log']},
            'PYATNYER': {'business_description': 'Authoritative current daily employee attendance table with '
                                                 'presence, absence, late, early-exit, leave, holiday and punch '
                                                 'information.',
                         'business_domains': ['attendance', 'employee', 'calendar'],
                         'extended_annotation': 'Employee Daily Attendance Master (Current). One row per employee '
                                                'per calendar day — presence, late-arrival, early-exit, on-leave, '
                                                'holiday, and absence flags, with genuine DATE-typed punch times. '
                                                'This table is used for daily attendance, late arrivals, absence '
                                                'record, employee presence, punch record, attendance flags. Use this '
                                                'table for late-arrival counts, absence counts, and any per-day '
                                                'attendance question by calendar date/year — this is the '
                                                'authoritative source for that. Distinct from `PYATNLOG` (a '
                                                'single-year 2017 denormalized extract for reporting) and '
                                                '`PYLATDTL`/`PYTEMLAT` (payroll-period summaries and a recalculation '
                                                'staging table respectively, not authoritative daily records). '
                                                '`PYLATEFL` only ever fires when PYPRESEN=1. `PYGRDCD1`/`PYDIVCDE` '
                                                'are structurally null for all rows before 2019.',
                         'grain': 'one employee per calendar date',
                         'legacy_description': 'Employee Daily Attendance Master (Current). One row per employee per '
                                               'calendar day — presence, late-arrival, early-exit, on-leave, '
                                               'holiday, and absence flags, with genuine DATE-typed punch times. '
                                               'This table is used for daily attendance, late arrivals, absence '
                                               'record, employee presence, punch record, attendance flags. Use this '
                                               'table for late-arrival counts, absence counts, and any per-day '
                                               'attendance question by calendar date/year — this is the '
                                               'authoritative source for that. Distinct from `PYATNLOG` (a '
                                               'single-year 2017 denormalized extract for reporting) and '
                                               '`PYLATDTL`/`PYTEMLAT` (payroll-period summaries and a recalculation '
                                               'staging table respectively, not authoritative daily records). '
                                               '`PYLATEFL` only ever fires when PYPRESEN=1. `PYGRDCD1`/`PYDIVCDE` '
                                               'are structurally null for all rows before 2019.',
                         'semantic_role': 'event',
                         'synonyms': ['daily attendance',
                                      'attendance master',
                                      'employee presence',
                                      'late arrival',
                                      'absence',
                                      'attendance record']},
            'PYATTSDL': {'business_description': 'Effective-dated work-shift and attendance schedule definition '
                                                 'including start, end and late-arrival cutoff times.',
                         'business_domains': ['attendance', 'schedule'],
                         'extended_annotation': "Attendance Shift Schedule Definition. Defines the company's "
                                                'work-shift schedules — named schedule codes, each with a '
                                                'date-ranged version specifying start time, end time, and the "late" '
                                                "cutoff time used to flag tardiness. Most of the company's history "
                                                'uses a single regular schedule (SC001), redefined periodically as '
                                                'office hours changed; a temporary two-shift split (SC002/SC003, '
                                                'morning/evening) existed briefly. Use this table for shift schedule '
                                                'definitions, office hours history, late-arrival cutoff times, and '
                                                'schedule codes.',
                         'grain': 'one schedule plus effective period',
                         'legacy_description': "Attendance Shift Schedule Definition. Defines the company's "
                                               'work-shift schedules — named schedule codes, each with a date-ranged '
                                               'version specifying start time, end time, and the "late" cutoff time '
                                               "used to flag tardiness. Most of the company's history uses a single "
                                               'regular schedule (SC001), redefined periodically as office hours '
                                               'changed; a temporary two-shift split (SC002/SC003, morning/evening) '
                                               'existed briefly. Use this table for shift schedule definitions, '
                                               'office hours history, late-arrival cutoff times, and schedule codes.',
                         'semantic_role': 'configuration',
                         'synonyms': ['attendance schedule', 'shift schedule', 'office hours', 'late cutoff']},
            'PYATTSFT': {'business_description': 'Assignment of an attendance shift or schedule to an employee for a '
                                                 'period or day.',
                         'business_domains': ['attendance', 'schedule', 'employee'],
                         'extended_annotation': 'Employee Shift Assignment (Manual, Dual-Shift Period). Records '
                                                'which shift schedule (morning SC002 or evening SC003) an individual '
                                                'employee was manually assigned to on a specific date, denormalizing '
                                                'the applicable start/end/late-cutoff times from PYATTSDL onto each '
                                                'row. Entirely confined to a roughly two-year window (Jan-2019 to '
                                                'Mar-2021) when the company ran a temporary two-shift system — the '
                                                'timing lines up closely with the COVID-19 pandemic period, strongly '
                                                'suggesting this was a staggered-shift measure to reduce office '
                                                "density, though that's inference rather than something stated in "
                                                'the data. Use this table for morning/evening shift assignments, '
                                                'dual-shift period attendance, and manually-logged shift schedules '
                                                'from 2019–2021.',
                         'grain': 'one employee plus schedule assignment',
                         'legacy_description': 'Employee Shift Assignment (Manual, Dual-Shift Period). Records which '
                                               'shift schedule (morning SC002 or evening SC003) an individual '
                                               'employee was manually assigned to on a specific date, denormalizing '
                                               'the applicable start/end/late-cutoff times from PYATTSDL onto each '
                                               'row. Entirely confined to a roughly two-year window (Jan-2019 to '
                                               'Mar-2021) when the company ran a temporary two-shift system — the '
                                               'timing lines up closely with the COVID-19 pandemic period, strongly '
                                               'suggesting this was a staggered-shift measure to reduce office '
                                               "density, though that's inference rather than something stated in the "
                                               'data. Use this table for morning/evening shift assignments, '
                                               'dual-shift period attendance, and manually-logged shift schedules '
                                               'from 2019–2021.',
                         'semantic_role': 'history',
                         'synonyms': ['employee shift', 'shift assignment', 'attendance roster']},
            'PYBNSDTL': {'business_description': 'Employee bonus-payment detail by bonus cycle and bonus type.',
                         'business_domains': ['payroll', 'bonus', 'benefits'],
                         'extended_annotation': 'Employee Bonus Payment Detail. Records individual bonus payments '
                                                'per employee per bonus cycle (month/year) — which bonus code, the '
                                                "amount, the employee's designation and basic-salary reference at "
                                                'the time, and a posting workflow status. Once a row is marked '
                                                "posted (PYPSTFLG='Y'), a trigger automatically propagates the bonus "
                                                'into the payroll summary system (PYSUMOTH) and inserts a '
                                                'corresponding record into PYCSTALL. Use this table for bonus '
                                                'payment history, festival/annual bonus records, and bonus posting '
                                                'status.',
                         'grain': 'one employee plus bonus cycle plus bonus code',
                         'legacy_description': 'Employee Bonus Payment Detail. Records individual bonus payments per '
                                               'employee per bonus cycle (month/year) — which bonus code, the '
                                               "amount, the employee's designation and basic-salary reference at the "
                                               'time, and a posting workflow status. Once a row is marked posted '
                                               "(PYPSTFLG='Y'), a trigger automatically propagates the bonus into "
                                               'the payroll summary system (PYSUMOTH) and inserts a corresponding '
                                               'record into PYCSTALL. Use this table for bonus payment history, '
                                               'festival/annual bonus records, and bonus posting status.',
                         'semantic_role': 'transaction',
                         'synonyms': ['bonus payment', 'festival bonus', 'incentive bonus']},
            'PYCMPDEF': {'business_description': 'Compensation and pay-scale template defining earning components '
                                                 'and amounts or percentages by rule, designation and effective '
                                                 'date.',
                         'business_domains': ['payroll', 'compensation'],
                         'extended_annotation': 'Designation Compensation Structure / Pay Scale Definition. Defines '
                                                'the standard compensation package for each designation (or '
                                                'designation-grouping "rule") — for a given pay rule and '
                                                'designation, effective from a specific date, it lists every earning '
                                                'component and either a flat amount or a percentage that makes up '
                                                "that role's standard pay structure. This is a template/policy "
                                                "table, not a per-employee record — it defines what a role's package "
                                                'should look like, which other processes (payroll runs, '
                                                'promotion/increment updates) presumably reference when setting an '
                                                "individual employee's actual pay. Use this table for standard "
                                                'salary structures by designation, pay scale definitions, '
                                                "compensation package breakdowns, and questions about what a role's "
                                                'base package includes.',
                         'grain': 'one pay rule plus designation plus effective period plus component',
                         'legacy_description': 'Designation Compensation Structure / Pay Scale Definition. Defines '
                                               'the standard compensation package for each designation (or '
                                               'designation-grouping "rule") — for a given pay rule and designation, '
                                               'effective from a specific date, it lists every earning component and '
                                               "either a flat amount or a percentage that makes up that role's "
                                               'standard pay structure. This is a template/policy table, not a '
                                               "per-employee record — it defines what a role's package should look "
                                               'like, which other processes (payroll runs, promotion/increment '
                                               "updates) presumably reference when setting an individual employee's "
                                               'actual pay. Use this table for standard salary structures by '
                                               'designation, pay scale definitions, compensation package breakdowns, '
                                               "and questions about what a role's base package includes.",
                         'semantic_role': 'configuration',
                         'synonyms': ['pay scale', 'compensation structure', 'salary structure']},
            'PYCODMAS': {'business_description': 'Universal discriminated business-code lookup master containing '
                                                 'many unrelated code domains.',
                         'business_domains': ['reference data',
                                              'employee',
                                              'organization',
                                              'payroll',
                                              'leave',
                                              'tax'],
                         'display_label_column': 'PYCODDES',
                         'extended_annotation': 'PYHDRCDE identifies the business code domain, PYSOFCDE the value '
                                                'inside that domain, and PYCODDES the label. Keep domain values in '
                                                'the code-domain subsystem rather than the table identity. PYCODMAS '
                                                'normally uses lookup company namespace 999.\n'
                                                '\n'
                                                'Universal Code Master. A single generic lookup table storing dozens '
                                                'of unrelated code/description lists (designations, leave types, '
                                                'districts, banks, deduction types, earning types, employee status, '
                                                'blood groups, education levels, and more), discriminated entirely '
                                                'by PYHDRCDE (header code) — there are 76+ distinct categories. This '
                                                'table is used for code master, lookup table, reference codes, '
                                                'designation codes, leave type codes, district codes, bank codes. '
                                                'Use this table for decoding any composite code (DG032, CT002, '
                                                'LV013, etc.) into its human-readable description, and for browsing '
                                                'what codes exist within a category. Critical join rule: codes '
                                                'referenced elsewhere are stored as a concatenated string (header + '
                                                'subcode); this table splits that across PYHDRCDE and PYSOFCDE — '
                                                'joins must use PYHDRCDE || PYSOFCDE = <code_column>, never PYSOFCDE '
                                                'alone. Header collision warning: some two-letter headers collide '
                                                'with unrelated business codes elsewhere in the schema — most '
                                                'dangerously, PYLEVDTL.PYLEVTYP values (CL001/EL001/SL001/BL001, '
                                                'meaning Casual/Earned/Sick/a 4th leave type) look like composite '
                                                "codes but must NOT be joined here, because this table's own "
                                                'CL/EL/SL/BL headers mean Education Class, Education Level, Sylhet '
                                                'districts, and Barisal districts respectively — an incorrect join '
                                                'here silently returns a plausible-looking wrong answer (e.g. a '
                                                'district name instead of a leave type).',
                         'grain': 'one code-domain discriminator plus subcode',
                         'legacy_description': 'Universal Code Master. A single generic lookup table storing dozens '
                                               'of unrelated code/description lists (designations, leave types, '
                                               'districts, banks, deduction types, earning types, employee status, '
                                               'blood groups, education levels, and more), discriminated entirely by '
                                               'PYHDRCDE (header code) — there are 76+ distinct categories. This '
                                               'table is used for code master, lookup table, reference codes, '
                                               'designation codes, leave type codes, district codes, bank codes. Use '
                                               'this table for decoding any composite code (DG032, CT002, LV013, '
                                               'etc.) into its human-readable description, and for browsing what '
                                               'codes exist within a category. Critical join rule: codes referenced '
                                               'elsewhere are stored as a concatenated string (header + subcode); '
                                               'this table splits that across PYHDRCDE and PYSOFCDE — joins must use '
                                               'PYHDRCDE || PYSOFCDE = <code_column>, never PYSOFCDE alone. Header '
                                               'collision warning: some two-letter headers collide with unrelated '
                                               'business codes elsewhere in the schema — most dangerously, '
                                               'PYLEVDTL.PYLEVTYP values (CL001/EL001/SL001/BL001, meaning '
                                               'Casual/Earned/Sick/a 4th leave type) look like composite codes but '
                                               "must NOT be joined here, because this table's own CL/EL/SL/BL "
                                               'headers mean Education Class, Education Level, Sylhet districts, and '
                                               'Barisal districts respectively — an incorrect join here silently '
                                               'returns a plausible-looking wrong answer (e.g. a district name '
                                               'instead of a leave type).',
                         'semantic_role': 'lookup',
                         'synonyms': ['code master', 'lookup master', 'reference code', 'business codes']},
            'PYCSTALL': {'business_description': 'Monthly employee payroll-component allocation recording earning '
                                                 'and deduction components and amounts for a payroll month.',
                         'business_domains': ['payroll', 'employee'],
                         'extended_annotation': 'Monthly Payroll Cost Component Allocation. One row per employee per '
                                                'payroll month per earning/deduction component — records which pay '
                                                'components apply to an employee that month. This table is used for '
                                                'payroll cost allocation, earning deduction applicability, monthly '
                                                'pay components, payroll component list. Use this table for "which '
                                                'pay components applied to employee X this month" and '
                                                'component-level payroll structure questions. Distinct from '
                                                '`PYFXTRNS` (standing/recurring component assignments, no date '
                                                'grain) and `PYDLYATN` (daily attendance-linked amounts, not monthly '
                                                'components).',
                         'grain': 'one employee plus payroll month plus component',
                         'legacy_description': 'Monthly Payroll Cost Component Allocation. One row per employee per '
                                               'payroll month per earning/deduction component — records which pay '
                                               'components apply to an employee that month. This table is used for '
                                               'payroll cost allocation, earning deduction applicability, monthly '
                                               'pay components, payroll component list. Use this table for "which '
                                               'pay components applied to employee X this month" and component-level '
                                               'payroll structure questions. Distinct from `PYFXTRNS` '
                                               '(standing/recurring component assignments, no date grain) and '
                                               '`PYDLYATN` (daily attendance-linked amounts, not monthly '
                                               'components).',
                         'semantic_role': 'transaction',
                         'synonyms': ['payroll component',
                                      'monthly payroll',
                                      'salary component',
                                      'earnings and deductions']},
            'PYDLYATN': {'business_description': 'Daily attendance-linked payroll and calculation data rather than '
                                                 'the authoritative attendance-status source.',
                         'business_domains': ['attendance', 'payroll'],
                         'extended_annotation': 'Daily Attendance-to-Payroll Value Log. One row per employee per '
                                                'attendance day, classified as regular attendance or a leave type, '
                                                'carrying a genuine per-day monetary value. This table is used for '
                                                'daily payroll value, daily wage rate, attendance cost, per-day pay '
                                                'value. Use this table for per-day cost/rate questions tied to '
                                                'attendance — distinct from PYATNYER, which is the better source for '
                                                'simple late/absent flag counting since this table has no late flag '
                                                'of its own.',
                         'grain': 'one employee plus date and payroll-attendance component',
                         'legacy_description': 'Daily Attendance-to-Payroll Value Log. One row per employee per '
                                               'attendance day, classified as regular attendance or a leave type, '
                                               'carrying a genuine per-day monetary value. This table is used for '
                                               'daily payroll value, daily wage rate, attendance cost, per-day pay '
                                               'value. Use this table for per-day cost/rate questions tied to '
                                               'attendance — distinct from PYATNYER, which is the better source for '
                                               'simple late/absent flag counting since this table has no late flag '
                                               'of its own.',
                         'semantic_role': 'transaction',
                         'synonyms': ['daily payroll attendance', 'attendance amount', 'payroll attendance']},
            'PYEMPMAS': {'business_description': 'Authoritative current employee master containing one record per '
                                                 "employee and the employee's current core HR attributes.",
                         'business_domains': ['employee', 'organization', 'payroll', 'leave'],
                         'display_label_column': 'PYEMPNAM',
                         'extended_annotation': 'Use PYEMPMAS for current employee attributes. Use PYGRWHDR for '
                                                'effective-dated HR change history and PYHEDDIF for formal '
                                                'organizational headship.\n'
                                                '\n'
                                                'Employee Master. One row per employee (511+ employees) — the '
                                                'authoritative source for employee category (PYCATCDE: '
                                                'Executive/Officer/Support Staff), designation, division, grade, and '
                                                'every other core employee attribute. This table is used for staff '
                                                'master, personnel record, employee directory, headcount, workforce '
                                                'record, employee profile. Use this table for employee lookups, '
                                                'headcount questions, designation/division/grade/category '
                                                "classification, and any question about a specific employee's core "
                                                'attributes. A question asking to group or count by "employee '
                                                'category" means`PYCATCDE` on this table, not any PYCODMAS row. Does '
                                                'not contain organizational headship/reporting-manager data — use '
                                                '`PYHEDDIF` for "who is the head of division X" questions, not '
                                                'seniority rank or any proxy on this table. Distinct from `PYADDMAS` '
                                                '(address/contact detail, separate table), `PYPRFMAS` '
                                                '(education/experience profile, separate table), and `PYGRWHDR` (the '
                                                "change-history log that actually writes into this table's core "
                                                'fields — `PYEMPMAS` reflects current state, `PYGRWHDR` is the audit '
                                                'trail).',
                         'grain': 'one row per employee',
                         'legacy_description': 'Employee Master. One row per employee (511+ employees) — the '
                                               'authoritative source for employee category (PYCATCDE: '
                                               'Executive/Officer/Support Staff), designation, division, grade, and '
                                               'every other core employee attribute. This table is used for staff '
                                               'master, personnel record, employee directory, headcount, workforce '
                                               'record, employee profile. Use this table for employee lookups, '
                                               'headcount questions, designation/division/grade/category '
                                               "classification, and any question about a specific employee's core "
                                               'attributes. A question asking to group or count by "employee '
                                               'category" means`PYCATCDE` on this table, not any PYCODMAS row. Does '
                                               'not contain organizational headship/reporting-manager data — use '
                                               '`PYHEDDIF` for "who is the head of division X" questions, not '
                                               'seniority rank or any proxy on this table. Distinct from `PYADDMAS` '
                                               '(address/contact detail, separate table), `PYPRFMAS` '
                                               '(education/experience profile, separate table), and `PYGRWHDR` (the '
                                               "change-history log that actually writes into this table's core "
                                               'fields — `PYEMPMAS` reflects current state, `PYGRWHDR` is the audit '
                                               'trail).',
                         'semantic_role': 'master',
                         'synonyms': ['employee master',
                                      'employee directory',
                                      'staff master',
                                      'personnel master',
                                      'workforce master']},
            'PYERINCL': {'business_description': 'Configuration mapping source code values or domains into payroll '
                                                 'earning components.',
                         'business_domains': ['payroll', 'mapping'],
                         'grain': 'one source code-domain value plus target component',
                         'legacy_description': 'Configuration mapping source code values or domains into payroll '
                                               'earning components.',
                         'semantic_role': 'configuration',
                         'synonyms': ['earning inclusion', 'payroll component mapping']},
            'PYERRLOG': {'business_description': 'Operational error log generated during payroll and HR batch '
                                                 'processing.',
                         'business_domains': ['payroll', 'operations', 'audit'],
                         'extended_annotation': 'A payroll batch-processing error log table. Every row records one '
                                                'failure encountered while running an automated payroll process for '
                                                'one employee — which procedure or form was executing, what table it '
                                                'was trying to read, and a human-readable error message. For '
                                                "example: the monthly payroll run tried to pull an employee's daily "
                                                'attendance to calculate their pay, and no attendance record existed '
                                                'for them that month, so the batch job logged an error instead of '
                                                'silently skipping it. PYSQLCDE and PYSQLERR are 100% NULL (all '
                                                'logged errors are application-level, not raw Oracle exceptions). '
                                                'PYERDDCD 100% NULL.',
                         'grain': 'one processing error occurrence',
                         'legacy_description': 'A payroll batch-processing error log table. Every row records one '
                                               'failure encountered while running an automated payroll process for '
                                               'one employee — which procedure or form was executing, what table it '
                                               'was trying to read, and a human-readable error message. For example: '
                                               "the monthly payroll run tried to pull an employee's daily attendance "
                                               'to calculate their pay, and no attendance record existed for them '
                                               'that month, so the batch job logged an error instead of silently '
                                               'skipping it. PYSQLCDE and PYSQLERR are 100% NULL (all logged errors '
                                               'are application-level, not raw Oracle exceptions). PYERDDCD 100% '
                                               'NULL.',
                         'semantic_role': 'event',
                         'synonyms': ['payroll error', 'processing error', 'batch error']},
            'PYEXTCUR': {'business_description': 'Employee language proficiency, skills, hobbies and '
                                                 'extra-curricular profile.',
                         'business_domains': ['employee', 'profile', 'skills'],
                         'extended_annotation': 'Coverage is sparse relative to the employee population. Absence of '
                                                'a row does not prove that an employee lacks the skill or language.\n'
                                                '\n'
                                                'Employee Skills & Language Proficiency. Records self-reported '
                                                'employee hobbies/extra-curricular activities and language '
                                                'proficiency levels (speaking/writing/reading/listening). This table '
                                                'is used for employee skills, language proficiency, hobbies, '
                                                'extra-curricular activities, language ability. Use this table for '
                                                'language-skill and hobby questions. Uses non-standard '
                                                "`COMPCODE`/`EMPLCODE` column names rather than this schema's usual "
                                                '`PYCOMCDE`/`PYEMPCDE` — join accordingly. Sparse coverage: only 22 '
                                                'of 511 employees have any record.',
                         'grain': 'one employee plus skill, language or activity record',
                         'legacy_description': 'Employee Skills & Language Proficiency. Records self-reported '
                                               'employee hobbies/extra-curricular activities and language '
                                               'proficiency levels (speaking/writing/reading/listening). This table '
                                               'is used for employee skills, language proficiency, hobbies, '
                                               'extra-curricular activities, language ability. Use this table for '
                                               'language-skill and hobby questions. Uses non-standard '
                                               "`COMPCODE`/`EMPLCODE` column names rather than this schema's usual "
                                               '`PYCOMCDE`/`PYEMPCDE` — join accordingly. Sparse coverage: only 22 '
                                               'of 511 employees have any record.',
                         'semantic_role': 'detail',
                         'synonyms': ['language skill',
                                      'language proficiency',
                                      'employee skill',
                                      'hobby',
                                      'extra curricular']},
            'PYFNDPRF': {'business_description': 'Employee provident-fund contribution and profile summary by fund '
                                                 'period.',
                         'business_domains': ['benefits', 'provident fund', 'payroll'],
                         'extended_annotation': 'Provident Fund Annual Contribution Summary. An annual Provident '
                                                'Fund (PF) contribution summary per employee, spanning fund-years '
                                                '2005–2017. this table is used for provident fund, PF contribution, '
                                                'retirement fund summary, employer/employee PF contribution. Use '
                                                'this table for annual PF contribution totals. EANMONTH is always '
                                                "'00', a whole-year sentinel, not a real month. Distinct from "
                                                '`PYTAXDTL`/`PYTXEMHS` (income tax, a different deduction category) '
                                                'despite both being payroll-deduction-adjacent.',
                         'grain': 'one employee plus fund period',
                         'legacy_description': 'Provident Fund Annual Contribution Summary. An annual Provident Fund '
                                               '(PF) contribution summary per employee, spanning fund-years '
                                               '2005–2017. this table is used for provident fund, PF contribution, '
                                               'retirement fund summary, employer/employee PF contribution. Use this '
                                               "table for annual PF contribution totals. EANMONTH is always '00', a "
                                               'whole-year sentinel, not a real month. Distinct from '
                                               '`PYTAXDTL`/`PYTXEMHS` (income tax, a different deduction category) '
                                               'despite both being payroll-deduction-adjacent.',
                         'semantic_role': 'summary',
                         'synonyms': ['provident fund', 'PF contribution', 'employee fund profile']},
            'PYFXTRNS': {'business_description': 'Standing or recurring payroll component assignments for employees.',
                         'business_domains': ['payroll', 'employee'],
                         'extended_annotation': 'Standing Payroll Component Assignment. One row per employee per '
                                                'earning/deduction component that stands as a recurring assignment — '
                                                'no date grain, since it represents a standing rule rather than a '
                                                'monthly instance. This table is used for standing deduction, '
                                                'recurring earning assignment, fixed payroll component, permanent '
                                                'deduction. Use this table for "what recurring pay components are '
                                                'assigned to employee X" — distinct from `PYCSTALL` (the monthly '
                                                'instance/applicability record) and `PYOTTRNS` (a much smaller, '
                                                'date-ranged override table for the same general concept).',
                         'grain': 'one employee plus recurring component',
                         'legacy_description': 'Standing Payroll Component Assignment. One row per employee per '
                                               'earning/deduction component that stands as a recurring assignment — '
                                               'no date grain, since it represents a standing rule rather than a '
                                               'monthly instance. This table is used for standing deduction, '
                                               'recurring earning assignment, fixed payroll component, permanent '
                                               'deduction. Use this table for "what recurring pay components are '
                                               'assigned to employee X" — distinct from `PYCSTALL` (the monthly '
                                               'instance/applicability record) and `PYOTTRNS` (a much smaller, '
                                               'date-ranged override table for the same general concept).',
                         'semantic_role': 'master',
                         'synonyms': ['fixed payroll component', 'recurring earning', 'recurring deduction']},
            'PYGRWDTL': {'business_description': 'Component-level financial and payroll detail associated with an '
                                                 'employee HR change event.',
                         'business_domains': ['employee', 'history', 'payroll'],
                         'extended_annotation': 'Employee Change/Growth Detail (component-level breakdown). The '
                                                'line-item detail table for PYGRWHDR — while PYGRWHDR captures one '
                                                "row per HR event with a full before/after snapshot of an employee's "
                                                'core attributes (grade, designation, base pay...), PYGRWDTL '
                                                'captures the component-by-component earning/deduction amount '
                                                'changes driving that same event: which specific pay component '
                                                'changed, its old and new amount, and any arrears generated. Use '
                                                'this table for detailed component-level payroll changes tied to '
                                                'promotions, increments, transfers, and other HR events, and for '
                                                'arrears amounts by component.',
                         'grain': 'one HR change document plus payroll component',
                         'legacy_description': 'Employee Change/Growth Detail (component-level breakdown). The '
                                               'line-item detail table for PYGRWHDR — while PYGRWHDR captures one '
                                               "row per HR event with a full before/after snapshot of an employee's "
                                               'core attributes (grade, designation, base pay...), PYGRWDTL captures '
                                               'the component-by-component earning/deduction amount changes driving '
                                               'that same event: which specific pay component changed, its old and '
                                               'new amount, and any arrears generated. Use this table for detailed '
                                               'component-level payroll changes tied to promotions, increments, '
                                               'transfers, and other HR events, and for arrears amounts by '
                                               'component.',
                         'semantic_role': 'detail',
                         'synonyms': ['promotion detail', 'increment component detail', 'salary change detail']},
            'PYGRWHDR': {'business_description': 'Effective-dated employee HR action history storing before and '
                                                 'after snapshots for promotions, increments, transfers, joining, '
                                                 'confirmation, resignation and related personnel changes.',
                         'business_domains': ['employee', 'history', 'promotion', 'transfer', 'organization'],
                         'extended_annotation': 'Employee Change/Growth History (Header). One row per HR event '
                                                '(promotion, increment, transfer, confirmation, resignation, etc.) '
                                                'per employee, with a full before/after snapshot of core attributes. '
                                                'This table is used for promotion history, salary change history, HR '
                                                'event log, employee change audit, increment record. Use this table '
                                                'for promotion/increment/transfer history and "what changed and '
                                                'when" questions. Distinct from `PYGRWDTL`.',
                         'grain': 'one employee HR-change document or event',
                         'legacy_description': 'Employee Change/Growth History (Header). One row per HR event '
                                               '(promotion, increment, transfer, confirmation, resignation, etc.) '
                                               'per employee, with a full before/after snapshot of core attributes. '
                                               'This table is used for promotion history, salary change history, HR '
                                               'event log, employee change audit, increment record. Use this table '
                                               'for promotion/increment/transfer history and "what changed and when" '
                                               'questions. Distinct from `PYGRWDTL`.',
                         'semantic_role': 'history',
                         'synonyms': ['employee change history',
                                      'promotion history',
                                      'HR action history',
                                      'increment history',
                                      'transfer history',
                                      'personnel change log']},
            'PYHEDASN': {'business_description': 'Definition and lookup of formal leadership or headship roles used '
                                                 'by organizational assignments.',
                         'business_domains': ['organization', 'leadership'],
                         'extended_annotation': 'Leadership Tier & Approval-Role Definition.',
                         'grain': 'one headship role definition',
                         'legacy_description': 'Leadership Tier & Approval-Role Definition.',
                         'semantic_role': 'lookup',
                         'synonyms': ['leadership role', 'headship role', 'functional designation']},
            'PYHEDDIF': {'business_description': 'Effective-dated formal organizational headship assignments such as '
                                                 'Team Leader and Head of Division.',
                         'business_domains': ['organization', 'leadership', 'employee'],
                         'extended_annotation': 'Division & Department Head Assignment. Tracks which employee '
                                                'currently holds (or has held) a formal leadership appointment — '
                                                'Team Leader of a specific division, Head of Division across all '
                                                'divisions in their unit, or a more senior organization-wide role '
                                                '(CTO, and likely CEO) — with a date-ranged effective period. '
                                                'Synonyms: division head, department head, head of division, team '
                                                'leader, functional head, division-in-charge, reporting head, '
                                                'organizational leadership assignment. Use this table for "who is '
                                                'the head/manager/team leader of division X" questions, headship '
                                                'history, and organizational leadership assignments over time. This '
                                                'is the authoritative source for organizational headship in this '
                                                'schema — no other table, including PYEMPMAS, contains this concept. '
                                                'PYFUNDES values decode directly via PYHEDASN.PYDIFCDE: FD001 = Team '
                                                'Leader (single division, PYDIVCDE always populated with a specific '
                                                "division), FD002 = Head of Division (broader scope, PYDIVCDE='ALL' "
                                                'in 14 of 17 cases), FD003 = C.T.O. (company-wide, PYGRDCDE/PYDIVCDE '
                                                "both 'ALL', confirmed on one row), FD004 = likely C.E.O., confirmed "
                                                'at medium confidence only (one row, corroborated by the same '
                                                'employee appearing as CEO in PYHEDASN, but not a direct '
                                                'code-to-label mapping the way FD001–FD003 are). Distinct from '
                                                "PYLEVDTL's PYDEPHED/PYSUBHED columns, which are one-off "
                                                'leave-approval workflow roles assigned per application, not '
                                                'standing organizational appointments — this table is the correct '
                                                'source for genuine "who manages this division" questions; '
                                                "PYLEVDTL's approver columns are not.",
                         'grain': 'one employee plus leadership assignment and effective period',
                         'legacy_description': 'Division & Department Head Assignment. Tracks which employee '
                                               'currently holds (or has held) a formal leadership appointment — Team '
                                               'Leader of a specific division, Head of Division across all divisions '
                                               'in their unit, or a more senior organization-wide role (CTO, and '
                                               'likely CEO) — with a date-ranged effective period. Synonyms: '
                                               'division head, department head, head of division, team leader, '
                                               'functional head, division-in-charge, reporting head, organizational '
                                               'leadership assignment. Use this table for "who is the '
                                               'head/manager/team leader of division X" questions, headship history, '
                                               'and organizational leadership assignments over time. This is the '
                                               'authoritative source for organizational headship in this schema — no '
                                               'other table, including PYEMPMAS, contains this concept. PYFUNDES '
                                               'values decode directly via PYHEDASN.PYDIFCDE: FD001 = Team Leader '
                                               '(single division, PYDIVCDE always populated with a specific '
                                               "division), FD002 = Head of Division (broader scope, PYDIVCDE='ALL' "
                                               'in 14 of 17 cases), FD003 = C.T.O. (company-wide, PYGRDCDE/PYDIVCDE '
                                               "both 'ALL', confirmed on one row), FD004 = likely C.E.O., confirmed "
                                               'at medium confidence only (one row, corroborated by the same '
                                               'employee appearing as CEO in PYHEDASN, but not a direct '
                                               'code-to-label mapping the way FD001–FD003 are). Distinct from '
                                               "PYLEVDTL's PYDEPHED/PYSUBHED columns, which are one-off "
                                               'leave-approval workflow roles assigned per application, not standing '
                                               'organizational appointments — this table is the correct source for '
                                               'genuine "who manages this division" questions; PYLEVDTL\'s approver '
                                               'columns are not.',
                         'semantic_role': 'history',
                         'synonyms': ['division head',
                                      'team leader',
                                      'department head',
                                      'organizational head',
                                      'functional head']},
            'PYHOLTAB': {'business_description': 'Calendar of specific company and public holidays.',
                         'business_domains': ['attendance', 'calendar'],
                         'extended_annotation': 'Company Holiday Calendar. The master list of company holidays — one '
                                                'row per holiday date with its description. Use this table for "is '
                                                'date X a holiday," holiday schedule lookups, and holiday-name '
                                                'questions. Distinct from `PYHOLOPN`, `PYATNYER`, `PYDLYATN`, whose '
                                                'own PYHOLDAY flags are presumably derived from this calendar rather '
                                                'than being the source of it. Real Bangladeshi public/religious '
                                                'holidays confirmed in the data (Eid, Buddha Purnima, Bengali New '
                                                'Year, May Day, Shab-e-Barat). This table is used for holiday '
                                                'calendar, public holiday list, non-working days, holiday master.',
                         'grain': 'one company plus holiday date',
                         'legacy_description': 'Company Holiday Calendar. The master list of company holidays — one '
                                               'row per holiday date with its description. Use this table for "is '
                                               'date X a holiday," holiday schedule lookups, and holiday-name '
                                               'questions. Distinct from `PYHOLOPN`, `PYATNYER`, `PYDLYATN`, whose '
                                               'own PYHOLDAY flags are presumably derived from this calendar rather '
                                               'than being the source of it. Real Bangladeshi public/religious '
                                               'holidays confirmed in the data (Eid, Buddha Purnima, Bengali New '
                                               'Year, May Day, Shab-e-Barat). This table is used for holiday '
                                               'calendar, public holiday list, non-working days, holiday master.',
                         'semantic_role': 'lookup',
                         'synonyms': ['holiday calendar', 'public holiday', 'company holiday']},
            'PYLATDTL': {'business_description': 'Payroll-period late and absence summary used for lateness and '
                                                 'attendance deductions.',
                         'business_domains': ['attendance', 'payroll'],
                         'coverage_note': 'No data after 2023-11. For late arrivals after that date use '
                                          'PYATNYER.PYLATEFL.',
                         'data_quality_flag': 'stale',
                         'extended_annotation': 'Historical payroll-period lateness summary; use PYATNYER for '
                                                'current calendar-date late-arrival questions.\n'
                                                '\n'
                                                'Payroll-Period Late & Absence Deduction Summary. A per-employee, '
                                                'per-payroll-period summary of late-attendance occurrences, '
                                                'absences, and the salary-deduction days calculated from them. This '
                                                'table is about late arrival deduction, absence deduction, payroll '
                                                'period lateness summary, salary deduction days. Use this table only '
                                                'for questions explicitly about salary deductions caused by '
                                                'lateness/absence — not for general "how many times was employee X '
                                                'late," which belongs to `PYATNYER`. `PYSALMON`/`PYSALYER` are '
                                                'payroll-cycle labels, not calendar month/year — some periods cross '
                                                'the calendar-year boundary. Coverage warning: this table has no '
                                                'data for 2024 onward and is missing 2021 entirely — a query for a '
                                                'recent year returning null/zero here is a coverage gap, not a real '
                                                'answer.',
                         'grain': 'one employee plus payroll period',
                         'legacy_description': 'Payroll-Period Late & Absence Deduction Summary. A per-employee, '
                                               'per-payroll-period summary of late-attendance occurrences, absences, '
                                               'and the salary-deduction days calculated from them. This table is '
                                               'about late arrival deduction, absence deduction, payroll period '
                                               'lateness summary, salary deduction days. Use this table only for '
                                               'questions explicitly about salary deductions caused by '
                                               'lateness/absence — not for general "how many times was employee X '
                                               'late," which belongs to `PYATNYER`. `PYSALMON`/`PYSALYER` are '
                                               'payroll-cycle labels, not calendar month/year — some periods cross '
                                               'the calendar-year boundary. Coverage warning: this table has no data '
                                               'for 2024 onward and is missing 2021 entirely — a query for a recent '
                                               'year returning null/zero here is a coverage gap, not a real answer.',
                         'semantic_role': 'summary',
                         'synonyms': ['late summary', 'lateness deduction', 'payroll attendance summary']},
            'PYLEVAPR': {'business_description': 'Finalized approved-leave record with requested and effective '
                                                 'approved leave periods.',
                         'business_domains': ['leave', 'employee'],
                         'extended_annotation': 'Approved Leave Record. Stores finalized/approved employee leave '
                                                'records with both the originally-requested and the '
                                                'effective/approved date range, plus Leave Fare Assistance (LFA) '
                                                'indicators. This table is about approved leave, leave approval '
                                                'record, LFA-linked leave, requested vs approved leave dates. Use '
                                                'this table for approved leave history and requested-vs-effective '
                                                'date comparisons. Does not expose the individual approval-chain '
                                                'steps — use `PYLEVDTL` for "who approved this" or "who\'s pending '
                                                'approval" questions.',
                         'grain': 'one approved leave record',
                         'legacy_description': 'Approved Leave Record. Stores finalized/approved employee leave '
                                               'records with both the originally-requested and the '
                                               'effective/approved date range, plus Leave Fare Assistance (LFA) '
                                               'indicators. This table is about approved leave, leave approval '
                                               'record, LFA-linked leave, requested vs approved leave dates. Use '
                                               'this table for approved leave history and requested-vs-effective '
                                               'date comparisons. Does not expose the individual approval-chain '
                                               'steps — use `PYLEVDTL` for "who approved this" or "who\'s pending '
                                               'approval" questions.',
                         'semantic_role': 'transaction',
                         'synonyms': ['approved leave', 'finalized leave', 'effective leave']},
            'PYLEVBAL': {'business_description': 'Historical leave-balance calculation, accrual events and balance '
                                                 'changes.',
                         'business_domains': ['leave', 'employee'],
                         'extended_annotation': 'Employee Leave Balance Calculation / Accrual. Stores '
                                                'employee-specific leave balance calculation records by leave code '
                                                'and leave year. It captures the opening/carry-forward balance, '
                                                'yearly leave entitlement or accrual, calculated current balance, '
                                                'reserved balance, and advance leave already availed, together with '
                                                'the relevant calculation and processing dates. Processed records '
                                                "are used to update the employee's operational leave balance. Use "
                                                'this table for employee leave balance calculations, yearly leave '
                                                'allocation/accrual, opening balance, current balance, and reserved '
                                                'balance.',
                         'grain': 'one employee plus leave code plus calculation period or event',
                         'legacy_description': 'Employee Leave Balance Calculation / Accrual. Stores '
                                               'employee-specific leave balance calculation records by leave code '
                                               'and leave year. It captures the opening/carry-forward balance, '
                                               'yearly leave entitlement or accrual, calculated current balance, '
                                               'reserved balance, and advance leave already availed, together with '
                                               'the relevant calculation and processing dates. Processed records are '
                                               "used to update the employee's operational leave balance. Use this "
                                               'table for employee leave balance calculations, yearly leave '
                                               'allocation/accrual, opening balance, current balance, and reserved '
                                               'balance.',
                         'semantic_role': 'history',
                         'synonyms': ['leave balance history', 'leave accrual', 'leave calculation']},
            'PYLEVDEF': {'business_description': 'Leave-rule definition mapping an employee leave rule to the leave '
                                                 'codes the employee is eligible to use.',
                         'business_domains': ['leave', 'policy'],
                         'grain': 'one company plus leave rule plus leave code',
                         'legacy_description': 'Leave-rule definition mapping an employee leave rule to the leave '
                                               'codes the employee is eligible to use.',
                         'semantic_role': 'configuration',
                         'synonyms': ['leave eligibility rule', 'leave entitlement rule', 'allowed leave types']},
            'PYLEVDTL': {'business_description': 'Employee leave application and multi-stage approval workflow from '
                                                 'request through final decision.',
                         'business_domains': ['leave', 'workflow', 'employee'],
                         'extended_annotation': 'Employee Leave Application & Multi-Stage Approval Detail. Stores '
                                                'the complete lifecycle of an individual employee leave application: '
                                                'the request itself (leave type, requested from/to dates, purpose), '
                                                'a nominated replacement/substitute employee to cover duties, and a '
                                                'sequential multi-person approval chain (up to five approval stages, '
                                                'each with its own approver ID, decision flag, and response date) '
                                                'plus a final verification/sign-off pair. It also carries Leave Fare '
                                                'Assistance (LFA) indicators and optional medical-document '
                                                'attachment metadata. One record represents one leave application '
                                                'from submission through final status. Use this table for employee '
                                                'leave requests, leave application details, leave approval '
                                                'chain/workflow, who approved or is pending approval on a leave, '
                                                'replacement/substitute employee for leave, leave application '
                                                'status, casual/earned/sick/medical leave requests, and leave '
                                                'applications by department or designation.',
                         'grain': 'one leave application',
                         'legacy_description': 'Employee Leave Application & Multi-Stage Approval Detail. Stores the '
                                               'complete lifecycle of an individual employee leave application: the '
                                               'request itself (leave type, requested from/to dates, purpose), a '
                                               'nominated replacement/substitute employee to cover duties, and a '
                                               'sequential multi-person approval chain (up to five approval stages, '
                                               'each with its own approver ID, decision flag, and response date) '
                                               'plus a final verification/sign-off pair. It also carries Leave Fare '
                                               'Assistance (LFA) indicators and optional medical-document attachment '
                                               'metadata. One record represents one leave application from '
                                               'submission through final status. Use this table for employee leave '
                                               'requests, leave application details, leave approval chain/workflow, '
                                               'who approved or is pending approval on a leave, '
                                               'replacement/substitute employee for leave, leave application status, '
                                               'casual/earned/sick/medical leave requests, and leave applications by '
                                               'department or designation.',
                         'semantic_role': 'transaction',
                         'synonyms': ['leave request',
                                      'leave application',
                                      'leave approval workflow',
                                      'replacement employee']},
            'PYLEVMST': {'business_description': 'Authoritative current employee leave balance by leave code.',
                         'business_domains': ['leave', 'employee'],
                         'extended_annotation': 'Employee Leave Balance Master (Operational). Stores the current, '
                                                'live leave balance per employee per leave code — the single '
                                                'operational record that every leave calculation and approval '
                                                'process ultimately updates. It holds the current available balance, '
                                                'leave taken/availed, any encashable portion, a reserved/overflow '
                                                'balance, and eligibility date windows. This is the table other '
                                                'leave-processing tables (balance calculators, approval triggers) '
                                                'write their results into, not a calculation or history table '
                                                "itself. Use this table for an employee's current leave balance, how "
                                                'many leave days someone has left, leave availed to date, leave '
                                                'encashment balance, and leave eligibility windows.',
                         'grain': 'one employee plus leave code',
                         'legacy_description': 'Employee Leave Balance Master (Operational). Stores the current, '
                                               'live leave balance per employee per leave code — the single '
                                               'operational record that every leave calculation and approval process '
                                               'ultimately updates. It holds the current available balance, leave '
                                               'taken/availed, any encashable portion, a reserved/overflow balance, '
                                               'and eligibility date windows. This is the table other '
                                               'leave-processing tables (balance calculators, approval triggers) '
                                               'write their results into, not a calculation or history table itself. '
                                               "Use this table for an employee's current leave balance, how many "
                                               'leave days someone has left, leave availed to date, leave encashment '
                                               'balance, and leave eligibility windows.',
                         'semantic_role': 'master',
                         'synonyms': ['current leave balance', 'leave available', 'leave entitlement balance']},
            'PYLEVPRO': {'business_description': 'Legacy leave-balance processing table superseded for current use '
                                                 'by newer leave-balance tables.',
                         'business_domains': ['leave', 'legacy'],
                         'coverage_note': 'Deprecated predecessor of PYLEVBAL; no data past 2023. Use PYLEVBAL, or '
                                          'PYLEVMST for the live balance.',
                         'data_quality_flag': 'deprecated',
                         'extended_annotation': 'Prefer PYLEVBAL for balance-calculation history and PYLEVMST for '
                                                'current balance.\n'
                                                '\n'
                                                'DEPRECATED predecessor of PYLEVBAL. Covers 2011-2023, LV001 (Earned '
                                                'Leave) only, and lacks the PYADVAVL column. For any leave-balance '
                                                'question about 2024+, or any leave code other than LV001, use '
                                                'PYLEVBAL. For the current live balance, use PYLEVMST.',
                         'grain': 'one employee plus leave code or period',
                         'legacy_description': 'DEPRECATED predecessor of PYLEVBAL. Covers 2011-2023, LV001 (Earned '
                                               'Leave) only, and lacks the PYADVAVL column. For any leave-balance '
                                               'question about 2024+, or any leave code other than LV001, use '
                                               'PYLEVBAL. For the current live balance, use PYLEVMST.',
                         'semantic_role': 'history',
                         'synonyms': ['legacy leave balance', 'old leave processing']},
            'PYLEVSTD': {'business_description': 'Ordered approval-stage definitions belonging to a leave approval '
                                                 'policy.',
                         'business_domains': ['leave', 'workflow'],
                         'extended_annotation': 'Leave Approval Policy Chain Detail (Setup Detail). Enumerates, for '
                                                'each policy document, the ordered sequence of employee-tier codes '
                                                'responsible for each approval stage — serial 1 is the first '
                                                "approver's tier, serial 2 the second, and so on. Use this table for "
                                                'the leave approval routing sequence and which tier approves at '
                                                'which stage of a leave policy.',
                         'grain': 'one policy document plus approval stage',
                         'legacy_description': 'Leave Approval Policy Chain Detail (Setup Detail). Enumerates, for '
                                               'each policy document, the ordered sequence of employee-tier codes '
                                               'responsible for each approval stage — serial 1 is the first '
                                               "approver's tier, serial 2 the second, and so on. Use this table for "
                                               'the leave approval routing sequence and which tier approves at which '
                                               'stage of a leave policy.',
                         'semantic_role': 'configuration',
                         'synonyms': ['leave approval stage', 'approval chain step']},
            'PYLEVSTP': {'business_description': 'Header and configuration for a leave approval policy or '
                                                 'approval-chain document.',
                         'business_domains': ['leave', 'workflow'],
                         'extended_annotation': 'Leave Approval Policy Header (Setup). Defines one leave-approval '
                                                'policy per document: which leave category it governs, which '
                                                "employee tier/grade-band it applies to, whether it's a tenure-based "
                                                'or grade-based policy, and — critically — how many approval stages '
                                                'that policy requires (PYNOOFAP). Use this table for leave policy '
                                                'configuration, how many approvals a leave type requires, and which '
                                                'employee grade/tier a leave policy covers. PYNOOFDY and PYEXPDTE '
                                                'are 100% NULL.',
                         'grain': 'one approval-policy document',
                         'legacy_description': 'Leave Approval Policy Header (Setup). Defines one leave-approval '
                                               'policy per document: which leave category it governs, which employee '
                                               "tier/grade-band it applies to, whether it's a tenure-based or "
                                               'grade-based policy, and — critically — how many approval stages that '
                                               'policy requires (PYNOOFAP). Use this table for leave policy '
                                               'configuration, how many approvals a leave type requires, and which '
                                               'employee grade/tier a leave policy covers. PYNOOFDY and PYEXPDTE are '
                                               '100% NULL.',
                         'semantic_role': 'configuration',
                         'synonyms': ['leave approval policy', 'approval workflow definition']},
            'PYLFADTL': {'business_description': 'Employee Leave Fare Assistance calculation and payment detail.',
                         'business_domains': ['leave', 'benefits', 'payroll'],
                         'extended_annotation': 'Leave Fare Assistance Payment Detail. Computes the actual LFA cash '
                                                'entitlement, broken down component-by-component against the '
                                                "employee's standard pay structure.Use this table for LFA payment "
                                                'amounts, LFA approval status, and LFA calculation breakdowns.',
                         'grain': 'one employee plus LFA transaction',
                         'legacy_description': 'Leave Fare Assistance Payment Detail. Computes the actual LFA cash '
                                               'entitlement, broken down component-by-component against the '
                                               "employee's standard pay structure.Use this table for LFA payment "
                                               'amounts, LFA approval status, and LFA calculation breakdowns.',
                         'semantic_role': 'transaction',
                         'synonyms': ['leave fare assistance', 'LFA detail', 'LFA payment']},
            'PYLFADUE': {'business_description': 'Employee Leave Fare Assistance eligibility and due-date schedule.',
                         'business_domains': ['leave', 'benefits'],
                         'extended_annotation': "Leave Fare Assistance Due-Date Schedule. Tracks each employee's "
                                                'next Leave Fare Assistance (LFA) eligibility window — when they '
                                                "next become due, the eligibility period, and whether it's been "
                                                'availed. Use this table for LFA eligibility scheduling, '
                                                "next-due-date lookups, and whether an employee's LFA is currently "
                                                'available to claim. Due Date Spans from 2010 to 2027.',
                         'grain': 'one employee plus LFA due cycle',
                         'legacy_description': "Leave Fare Assistance Due-Date Schedule. Tracks each employee's next "
                                               'Leave Fare Assistance (LFA) eligibility window — when they next '
                                               "become due, the eligibility period, and whether it's been availed. "
                                               'Use this table for LFA eligibility scheduling, next-due-date '
                                               "lookups, and whether an employee's LFA is currently available to "
                                               'claim. Due Date Spans from 2010 to 2027.',
                         'semantic_role': 'history',
                         'synonyms': ['LFA due', 'LFA eligibility date', 'leave fare due']},
            'PYLFAMPR': {'business_description': 'Company-level Leave Fare Assistance policy parameters such as '
                                                 'leave-day requirements and application lead time.',
                         'business_domains': ['leave', 'benefits'],
                         'grain': 'one company plus LFA policy or component',
                         'legacy_description': 'Company-level Leave Fare Assistance policy parameters such as '
                                               'leave-day requirements and application lead time.',
                         'semantic_role': 'configuration',
                         'synonyms': ['LFA policy', 'leave fare rules']},
            'PYLONADV': {'business_description': 'Employee loan and salary-advance lifecycle including principal, '
                                                 'installments, repayments, balance and waiver information.',
                         'business_domains': ['benefits', 'loan', 'payroll'],
                         'extended_annotation': 'Employee Loan & Advance. Tracks employee loans and salary advances '
                                                '— loan type, principal, installment schedule, payments made, '
                                                'outstanding balance, and closure/waiver detail. Use this table for '
                                                'employee loan history, outstanding loan balances, '
                                                'house-building/car/other advance types, and loan repayment status.',
                         'grain': 'one employee plus loan or advance document',
                         'legacy_description': 'Employee Loan & Advance. Tracks employee loans and salary advances — '
                                               'loan type, principal, installment schedule, payments made, '
                                               'outstanding balance, and closure/waiver detail. Use this table for '
                                               'employee loan history, outstanding loan balances, '
                                               'house-building/car/other advance types, and loan repayment status.',
                         'semantic_role': 'transaction',
                         'synonyms': ['employee loan', 'staff loan', 'salary advance', 'loan balance']},
            'PYMOVDTL': {'business_description': 'Employee same-day official movement, field-visit or out-of-office '
                                                 'records with out and in times.',
                         'business_domains': ['attendance', 'movement'],
                         'extended_annotation': "Movement Register Detail. Logs an employee's midday movement out of "
                                                'the office during working hours — a client visit, meeting, or '
                                                'field-support trip — with a specific out-time and back-in-time on '
                                                'the same day, client/project reference codes, and a free-text '
                                                'reason and resolution note. Use this table for midday movement '
                                                'records, client visit logs, on-site support visits, and same-day '
                                                'out-of-office movement.',
                         'grain': 'one employee plus movement record',
                         'legacy_description': "Movement Register Detail. Logs an employee's midday movement out of "
                                               'the office during working hours — a client visit, meeting, or '
                                               'field-support trip — with a specific out-time and back-in-time on '
                                               'the same day, client/project reference codes, and a free-text reason '
                                               'and resolution note. Use this table for midday movement records, '
                                               'client visit logs, on-site support visits, and same-day '
                                               'out-of-office movement.',
                         'semantic_role': 'transaction',
                         'synonyms': ['movement register', 'field visit', 'official movement', 'client visit']},
            'PYOTTRNS': {'business_description': 'Effective-dated payroll-component override or additional '
                                                 'assignment for an employee.',
                         'business_domains': ['payroll', 'employee'],
                         'grain': 'one employee plus component plus effective period',
                         'legacy_description': 'Effective-dated payroll-component override or additional assignment '
                                               'for an employee.',
                         'semantic_role': 'transaction',
                         'synonyms': ['payroll override', 'temporary deduction', 'temporary earning']},
            'PYPCYCLE': {'business_description': 'Payroll processing-cycle calendar and control information.',
                         'business_domains': ['payroll', 'calendar'],
                         'extended_annotation': 'Master Payroll Cycle / Run Calendar. The control table for the '
                                                "company's monthly payroll batch runs — one row per (employee "
                                                'category, calendar month), recording the attendance-cutoff dates, '
                                                "the pay period's working-day/hour assumptions, and the run's "
                                                'processing/posting status. Use this table for payroll run calendar, '
                                                'payroll cycle status, and monthly processing/posting history.',
                         'grain': 'one company plus payroll cycle plus month and year',
                         'legacy_description': 'Master Payroll Cycle / Run Calendar. The control table for the '
                                               "company's monthly payroll batch runs — one row per (employee "
                                               'category, calendar month), recording the attendance-cutoff dates, '
                                               "the pay period's working-day/hour assumptions, and the run's "
                                               'processing/posting status. Use this table for payroll run calendar, '
                                               'payroll cycle status, and monthly processing/posting history.',
                         'semantic_role': 'configuration',
                         'synonyms': ['payroll cycle', 'salary cycle', 'payroll calendar', 'pay run']},
            'PYPRFMAS': {'business_description': 'Employee education qualifications and prior employment or '
                                                 'experience profile.',
                         'business_domains': ['employee', 'profile', 'education', 'experience'],
                         'extended_annotation': "Employee Education & Prior Experience Profile. Stores an employee's "
                                                'educational qualifications and prior work experience as a set of '
                                                'ranked entries — up to several education levels (SSC, HSC, '
                                                "Bachelor's, Master's...) and up to several prior employers, each "
                                                'with an institution/employer name, field of study or role, and '
                                                'passing year. Use this table for employee educational background, '
                                                'qualifications, prior employment history, and academic '
                                                'discipline/degree questions.',
                         'grain': 'one employee plus profile category and sequence',
                         'legacy_description': "Employee Education & Prior Experience Profile. Stores an employee's "
                                               'educational qualifications and prior work experience as a set of '
                                               'ranked entries — up to several education levels (SSC, HSC, '
                                               "Bachelor's, Master's...) and up to several prior employers, each "
                                               'with an institution/employer name, field of study or role, and '
                                               'passing year. Use this table for employee educational background, '
                                               'qualifications, prior employment history, and academic '
                                               'discipline/degree questions.',
                         'semantic_role': 'detail',
                         'synonyms': ['education profile',
                                      'qualification',
                                      'academic history',
                                      'employment history',
                                      'previous employer']},
            'PYPROMAS': {'business_description': 'Configuration defining designation progression and promotion rules '
                                                 'and eligibility periods.',
                         'business_domains': ['employee', 'promotion', 'organization'],
                         'grain': 'one promotion rule',
                         'legacy_description': 'Configuration defining designation progression and promotion rules '
                                               'and eligibility periods.',
                         'semantic_role': 'configuration',
                         'synonyms': ['promotion rule', 'promotion path', 'designation progression']},
            'PYPSCMAS': {'business_description': 'Separation and post-service condition configuration mapping '
                                                 'separation conditions to benefit or gratuity percentages.',
                         'business_domains': ['benefits', 'separation', 'gratuity'],
                         'display_label_column': 'PYPSCDES',
                         'grain': 'one separation-condition rule',
                         'legacy_description': 'Separation and post-service condition configuration mapping '
                                               'separation conditions to benefit or gratuity percentages.',
                         'semantic_role': 'configuration',
                         'synonyms': ['separation condition', 'gratuity condition', 'service termination benefit']},
            'PYSALHLD': {'business_description': "Effective-dated periods during which an employee's salary is held "
                                                 'or suspended from normal processing.',
                         'business_domains': ['employee', 'payroll'],
                         'grain': 'one employee plus salary-hold period',
                         'legacy_description': "Effective-dated periods during which an employee's salary is held or "
                                               'suspended from normal processing.',
                         'semantic_role': 'history',
                         'synonyms': ['salary hold', 'salary withheld', 'pay hold']},
            'PYSUMATN_LOG': {'business_description': 'Consolidated payroll-source transaction log spanning '
                                                     'attendance and multiple source modules.',
                             'business_domains': ['payroll', 'attendance', 'audit'],
                             'extended_annotation': 'Master Payroll Transaction Consolidation Log. The central, '
                                                    'all-source payroll transaction consolidation log for this '
                                                    'company — every earning, deduction, loan installment, standing '
                                                    'assignment, arrear, and regular payroll amount posted to an '
                                                    'employee, tagged with which subsystem generated it (PYSOURCE). '
                                                    'Use this table for payroll consolidation log, master earnings '
                                                    'and deductions log, all-source payroll posting log, GL-ready '
                                                    'payroll transaction log, payroll summary log. Distinct from '
                                                    '`PYSUMOTH` and `PYCSTALL`. This table is the transaction-level '
                                                    'consolidation feeding the same payroll process from many more '
                                                    'upstream sources, and additionally carries GL-posting metadata '
                                                    '(`POSTDATE`) that `PYCSTALL` does not have. If a question '
                                                    'involves loan repayments, arrears, or which subsystem generated '
                                                    'a payroll amount, this table is the one to use; PYCSTALL is '
                                                    'better for "what components apply to employee X this month."',
                             'grain': 'one employee plus period plus component plus source',
                             'legacy_description': 'Master Payroll Transaction Consolidation Log. The central, '
                                                   'all-source payroll transaction consolidation log for this '
                                                   'company — every earning, deduction, loan installment, standing '
                                                   'assignment, arrear, and regular payroll amount posted to an '
                                                   'employee, tagged with which subsystem generated it (PYSOURCE). '
                                                   'Use this table for payroll consolidation log, master earnings '
                                                   'and deductions log, all-source payroll posting log, GL-ready '
                                                   'payroll transaction log, payroll summary log. Distinct from '
                                                   '`PYSUMOTH` and `PYCSTALL`. This table is the transaction-level '
                                                   'consolidation feeding the same payroll process from many more '
                                                   'upstream sources, and additionally carries GL-posting metadata '
                                                   '(`POSTDATE`) that `PYCSTALL` does not have. If a question '
                                                   'involves loan repayments, arrears, or which subsystem generated '
                                                   'a payroll amount, this table is the one to use; PYCSTALL is '
                                                   'better for "what components apply to employee X this month."',
                             'semantic_role': 'history',
                             'synonyms': ['payroll posting log',
                                          'payroll source log',
                                          'consolidated transaction log']},
            'PYSUMOTH': {'business_description': 'Posted employee other earnings such as bonus and Leave Fare '
                                                 'Assistance amounts integrated into payroll.',
                         'business_domains': ['payroll', 'benefits'],
                         'extended_annotation': 'Bonus & LFA Payment Summary Log. Summary log of "other" '
                                                '(non-core-salary) earnings specifically — bonus payments and LFA '
                                                '(Leave Fare Assistance) payments — posted per employee, broken into '
                                                'individual component/transaction lines. Use this table for bonus '
                                                'payment log, LFA payment log, other-earnings summary, non-salary '
                                                'payment log, miscellaneous earning postings. Distinct from '
                                                '`PYSUMATN_LOG`. If a question is specifically about bonus or LFA '
                                                'payment postings, prefer this table.',
                         'grain': 'one employee plus payroll period plus other component',
                         'legacy_description': 'Bonus & LFA Payment Summary Log. Summary log of "other" '
                                               '(non-core-salary) earnings specifically — bonus payments and LFA '
                                               '(Leave Fare Assistance) payments — posted per employee, broken into '
                                               'individual component/transaction lines. Use this table for bonus '
                                               'payment log, LFA payment log, other-earnings summary, non-salary '
                                               'payment log, miscellaneous earning postings. Distinct from '
                                               '`PYSUMATN_LOG`. If a question is specifically about bonus or LFA '
                                               'payment postings, prefer this table.',
                         'semantic_role': 'summary',
                         'synonyms': ['other earning summary', 'bonus posting', 'LFA posting']},
            'PYTAXDTL': {'business_description': 'Employee payroll income-tax deduction detail by component or '
                                                 'document.',
                         'business_domains': ['tax', 'payroll'],
                         'extended_annotation': 'Employee Income Tax Deduction Detail. Monthly income-tax deduction '
                                                'detail per employee, broken down component-by-component against the '
                                                "employee's standard PYCMPDEF pay structure — the same per-component "
                                                'calculation pattern already confirmed for LFA in PYLFADTL. Use this '
                                                'table for employee income tax deduction history, monthly tax '
                                                'withholding, tax-by-earning-component breakdowns, and payroll tax '
                                                'calculation questions. This table is about employee tax deduction, '
                                                'income tax detail, monthly tax withholding, tax by earning '
                                                'component, payroll tax calculation.',
                         'grain': 'one employee plus tax component or transaction',
                         'legacy_description': 'Employee Income Tax Deduction Detail. Monthly income-tax deduction '
                                               'detail per employee, broken down component-by-component against the '
                                               "employee's standard PYCMPDEF pay structure — the same per-component "
                                               'calculation pattern already confirmed for LFA in PYLFADTL. Use this '
                                               'table for employee income tax deduction history, monthly tax '
                                               'withholding, tax-by-earning-component breakdowns, and payroll tax '
                                               'calculation questions. This table is about employee tax deduction, '
                                               'income tax detail, monthly tax withholding, tax by earning '
                                               'component, payroll tax calculation.',
                         'semantic_role': 'transaction',
                         'synonyms': ['tax deduction', 'payroll tax detail']},
            'PYTEMLAT': {'business_description': 'Temporary or recalculation staging data used during attendance and '
                                                 'lateness calculations.',
                         'business_domains': ['attendance', 'processing'],
                         'extended_annotation': 'Attendance Recalculation Staging Log. A staging/recalculation table '
                                                'for daily attendance records, structurally identical to PYATNYER '
                                                '(same columns, same flag set) but allowing multiple recorded '
                                                'versions of the same employee-day, one per calculation run. Use '
                                                'this table for attendance recalculation history and staging-level '
                                                'correction records — not for current or authoritative daily '
                                                'attendance figures, which belong to PYATNYER. This table is used '
                                                'for temporary attendance recalculation, late-arrival recalculation '
                                                'staging, attendance correction staging, draft daily attendance. '
                                                'Distinct from `PYATNYER`. This table captures multiple '
                                                'recalculation passes over the same day, not a single final '
                                                'record.Best read as a working/staging area that daily attendance '
                                                'figures pass through (potentially being recomputed by different '
                                                'operators or batch jobs) before `PYATNYER` is treated as '
                                                'authoritative. Do not sum or count rows from this table as if each '
                                                'row were an independent, non-overlapping attendance day — '
                                                'duplicates will inflate any total.',
                         'grain': 'one employee plus date plus recalculation instance',
                         'legacy_description': 'Attendance Recalculation Staging Log. A staging/recalculation table '
                                               'for daily attendance records, structurally identical to PYATNYER '
                                               '(same columns, same flag set) but allowing multiple recorded '
                                               'versions of the same employee-day, one per calculation run. Use this '
                                               'table for attendance recalculation history and staging-level '
                                               'correction records — not for current or authoritative daily '
                                               'attendance figures, which belong to PYATNYER. This table is used for '
                                               'temporary attendance recalculation, late-arrival recalculation '
                                               'staging, attendance correction staging, draft daily attendance. '
                                               'Distinct from `PYATNYER`. This table captures multiple recalculation '
                                               'passes over the same day, not a single final record.Best read as a '
                                               'working/staging area that daily attendance figures pass through '
                                               '(potentially being recomputed by different operators or batch jobs) '
                                               'before `PYATNYER` is treated as authoritative. Do not sum or count '
                                               'rows from this table as if each row were an independent, '
                                               'non-overlapping attendance day — duplicates will inflate any total.',
                         'semantic_role': 'staging',
                         'synonyms': ['attendance staging', 'late recalculation', 'temporary attendance']},
            'PYTRNBAK': {'business_description': 'Employee training and course history including course period, '
                                                 'type, location, organization and result.',
                         'business_domains': ['employee', 'training', 'development'],
                         'grain': 'one employee plus training record',
                         'legacy_description': 'Employee training and course history including course period, type, '
                                               'location, organization and result.',
                         'semantic_role': 'history',
                         'synonyms': ['training history', 'training course', 'staff development', 'employee course']},
            'PYTXAMST': {'business_description': 'Effective-dated tax treatment configuration for payroll earning '
                                                 'and deduction components.',
                         'business_domains': ['tax', 'payroll'],
                         'grain': 'one tax class plus component plus effective period',
                         'legacy_description': 'Effective-dated tax treatment configuration for payroll earning and '
                                               'deduction components.',
                         'semantic_role': 'configuration',
                         'synonyms': ['tax component rule', 'taxable earning rule']},
            'PYTXDSMS': {'business_description': 'Effective-dated designation-level tax deduction and exemption '
                                                 'configuration.',
                         'business_domains': ['tax', 'employee'],
                         'grain': 'one designation plus deduction type plus effective period',
                         'legacy_description': 'Effective-dated designation-level tax deduction and exemption '
                                               'configuration.',
                         'semantic_role': 'configuration',
                         'synonyms': ['designation tax rule', 'tax deduction rule']},
            'PYTXDSPB': {'business_description': 'Employee and designation-level tax benefit or deduction override '
                                                 'configuration.',
                         'business_domains': ['tax', 'employee'],
                         'grain': 'one employee or designation plus rule plus period',
                         'legacy_description': 'Employee and designation-level tax benefit or deduction override '
                                               'configuration.',
                         'semantic_role': 'configuration',
                         'synonyms': ['employee tax benefit', 'personal tax deduction rule']},
            'PYTXEMHS': {'business_description': 'Employee periodic tax ledger containing assessed, paid, balance '
                                                 'and related tax amounts.',
                         'business_domains': ['tax', 'employee'],
                         'extended_annotation': 'Employee Monthly Tax Ledger. A monthly running tax ledger per '
                                                'employee — due amount, accumulated amount, amount paid, running '
                                                'balance, and rebate, tracked month by month. Use this table for '
                                                'employee tax balance history, monthly tax payment tracking, tax '
                                                'rebate amounts, and outstanding/overpaid tax balance questions.This '
                                                'table is about employee tax ledger, monthly tax balance, tax '
                                                'payment history, tax rebate, tax due and paid. Distinct from '
                                                '`PYTAXDTL`. This table is the monthly rollup ledger — one row per '
                                                'employee per month with a running balance. If a question is about a '
                                                "specific earning component's tax, use PYTAXDTL; if it's about an "
                                                "employee's overall monthly tax position or balance, use this table.",
                         'grain': 'one employee plus tax period',
                         'legacy_description': 'Employee Monthly Tax Ledger. A monthly running tax ledger per '
                                               'employee — due amount, accumulated amount, amount paid, running '
                                               'balance, and rebate, tracked month by month. Use this table for '
                                               'employee tax balance history, monthly tax payment tracking, tax '
                                               'rebate amounts, and outstanding/overpaid tax balance questions.This '
                                               'table is about employee tax ledger, monthly tax balance, tax payment '
                                               'history, tax rebate, tax due and paid. Distinct from `PYTAXDTL`. '
                                               'This table is the monthly rollup ledger — one row per employee per '
                                               'month with a running balance. If a question is about a specific '
                                               "earning component's tax, use PYTAXDTL; if it's about an employee's "
                                               'overall monthly tax position or balance, use this table.',
                         'semantic_role': 'history',
                         'synonyms': ['employee tax history', 'monthly tax ledger', 'tax balance']},
            'PYTXPMTR': {'business_description': 'Company tax-payment and remittance register by tax month and year.',
                         'business_domains': ['tax', 'payroll'],
                         'grain': 'one company plus tax payment record',
                         'legacy_description': 'Company tax-payment and remittance register by tax month and year.',
                         'semantic_role': 'transaction',
                         'synonyms': ['tax remittance', 'company tax payment', 'tax authority payment']},
            'PYTXREBT': {'business_description': 'Investment and tax rebate policy with percentage and maximum '
                                                 'limits.',
                         'business_domains': ['tax'],
                         'grain': 'one rebate rule plus effective period',
                         'legacy_description': 'Investment and tax rebate policy with percentage and maximum limits.',
                         'semantic_role': 'configuration',
                         'synonyms': ['tax rebate', 'investment rebate']},
            'PYTXSLST': {'business_description': 'Income-tax slab master with income boundaries and tax percentages.',
                         'business_domains': ['tax'],
                         'grain': 'one tax slab plus effective period and category',
                         'legacy_description': 'Income-tax slab master with income boundaries and tax percentages.',
                         'semantic_role': 'configuration',
                         'synonyms': ['tax bracket', 'tax slab', 'income tax band']},
            'PYVRTRNS': {'business_description': 'Manual or variable one-off payroll adjustments and component '
                                                 'transactions.',
                         'business_domains': ['payroll', 'employee'],
                         'extended_annotation': 'Ad-Hoc Manual Payroll Adjustment Log. A log of one-off, '
                                                'manually-entered payroll adjustments — irregular salary '
                                                'corrections, missed allowances, mistaken deductions, and '
                                                'partial-month pay fixes — each with a free-text explanation of why '
                                                'the adjustment was made. Use this table for manual payroll '
                                                'correction history, ad-hoc salary adjustment reasons, and one-off '
                                                'deduction/earning corrections. This table is about variable '
                                                'transaction, manual payroll adjustment, ad-hoc salary correction, '
                                                'one-off deduction, payroll correction narrative. Distinct from '
                                                '`PYFXTRNS` and `PYCSTALL`. This table is specifically irregular, '
                                                'manually-justified, one-time corrections. Every row in this table '
                                                'dates from 2008–2011 only — no rows exist after Sep-2011. Treat '
                                                'this as a closed historical log, not an active table for '
                                                'recent-period questions.',
                         'grain': 'one employee plus period plus adjustment component',
                         'legacy_description': 'Ad-Hoc Manual Payroll Adjustment Log. A log of one-off, '
                                               'manually-entered payroll adjustments — irregular salary corrections, '
                                               'missed allowances, mistaken deductions, and partial-month pay fixes '
                                               '— each with a free-text explanation of why the adjustment was made. '
                                               'Use this table for manual payroll correction history, ad-hoc salary '
                                               'adjustment reasons, and one-off deduction/earning corrections. This '
                                               'table is about variable transaction, manual payroll adjustment, '
                                               'ad-hoc salary correction, one-off deduction, payroll correction '
                                               'narrative. Distinct from `PYFXTRNS` and `PYCSTALL`. This table is '
                                               'specifically irregular, manually-justified, one-time corrections. '
                                               'Every row in this table dates from 2008–2011 only — no rows exist '
                                               'after Sep-2011. Treat this as a closed historical log, not an active '
                                               'table for recent-period questions.',
                         'semantic_role': 'transaction',
                         'synonyms': ['variable payroll',
                                      'payroll adjustment',
                                      'manual earning',
                                      'manual deduction']},
            'PYWKNMAS': {'business_description': 'Effective-dated recurring weekly-off and weekend rules.',
                         'business_domains': ['attendance', 'calendar'],
                         'extended_annotation': 'Weekly Off / Weekend Definition. Use this table for determining '
                                                'which days of the week are non-working (weekly off) days for a '
                                                'given company, for any date-range calculation that needs to '
                                                'distinguish scheduled working days from weekly off days (e.g. "how '
                                                'many working days between X and Y", payroll day-counting, '
                                                'attendance rate calculations). Synonyms: weekend master, weekly off '
                                                'definition, non-working day rule. Distinct from PYHOLTAB (specific '
                                                'calendar holidays, e.g. Eid, Victory Day) — PYWKNMAS defines the '
                                                'recurring weekly pattern (which days of the week are off), PYHOLTAB '
                                                'defines specific one-off dates that are off regardless of weekday. '
                                                'A full "non-working day" calculation needs both.',
                         'grain': 'one company plus weekday plus effective period',
                         'legacy_description': 'Weekly Off / Weekend Definition. Use this table for determining '
                                               'which days of the week are non-working (weekly off) days for a given '
                                               'company, for any date-range calculation that needs to distinguish '
                                               'scheduled working days from weekly off days (e.g. "how many working '
                                               'days between X and Y", payroll day-counting, attendance rate '
                                               'calculations). Synonyms: weekend master, weekly off definition, '
                                               'non-working day rule. Distinct from PYHOLTAB (specific calendar '
                                               'holidays, e.g. Eid, Victory Day) — PYWKNMAS defines the recurring '
                                               'weekly pattern (which days of the week are off), PYHOLTAB defines '
                                               'specific one-off dates that are off regardless of weekday. A full '
                                               '"non-working day" calculation needs both.',
                         'semantic_role': 'configuration',
                         'synonyms': ['weekend rule', 'weekly off', 'non-working weekday']}},
 'target': {'datasource_id': 'ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd',
            'engine': 'oracle',
            'name': 'HR Test DB Dump',
            'schema': 'orbhrm',
            'tenant_id': 'InsightX'},
 'trusted_relationship_source_datasource_id': '4a969ece-60be-44fd-a011-3d388d3dabc5',
 'waves': {'1': ['PYEMPMAS',
                 'PYCODMAS',
                 'PYATNYER',
                 'PYACSLOG',
                 'PYACSENY',
                 'ABSENT_APPROVAL_APPLICATION',
                 'PYATTSDL',
                 'PYATTSFT',
                 'PYHOLTAB',
                 'PYWKNMAS',
                 'PYMOVDTL',
                 'PYLEVDTL',
                 'PYLEVAPR',
                 'PYLEVMST',
                 'PYLEVBAL',
                 'PYLEVDEF',
                 'PYGRWHDR',
                 'PYEXTCUR',
                 'PYCSTALL',
                 'PYBNSDTL',
                 'PYPRFMAS',
                 'PYHEDDIF',
                 'PYLONADV'],
           '2': ['PYADDMAS',
                 'PYTRNBAK',
                 'PYHEDASN',
                 'PYGRWDTL',
                 'PYPROMAS',
                 'PYSALHLD',
                 'PYASBECL',
                 'PYFNDPRF',
                 'PYACSUSR',
                 'PYATNLOG',
                 'PYDLYATN',
                 'PYLATDTL',
                 'PYTEMLAT',
                 'PYLEVPRO',
                 'PYLEVSTP',
                 'PYLEVSTD',
                 'PYLFADTL',
                 'PYLFADUE',
                 'PYLFAMPR'],
           '3': ['PYFXTRNS',
                 'PYVRTRNS',
                 'PYSUMOTH',
                 'PYSUMATN_LOG',
                 'PYOTTRNS',
                 'PYCMPDEF',
                 'PYPCYCLE',
                 'PYERINCL',
                 'PYERRLOG',
                 'PYTAXDTL',
                 'PYTXEMHS',
                 'PYTXAMST',
                 'PYTXDSMS',
                 'PYTXDSPB',
                 'PYTXPMTR',
                 'PYTXREBT',
                 'PYTXSLST',
                 'PYPSCMAS']}}


TARGET = CATALOG["target"]
DS_UUID = uuid.UUID(TARGET["datasource_id"])
REVIEW_REQUIRED = set(CATALOG["review_required_columns"])


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Bulk-load reviewed hierarchical ORBHRM annotations")
    p.add_argument("--wave", choices=("1", "2", "3", "all"), default="all",
                   help="Curated annotation wave to validate/apply. Default: all.")
    p.add_argument("--apply", action="store_true", help="Write changes. Default is dry-run.")
    p.add_argument("--force-curated", action="store_true",
                   help="Overwrite nonblank frontend edits with catalog values. Default preserves edits.")
    p.add_argument("--reindex", action="store_true",
                   help="After apply, force rebuild table/column indexes and AGE for the target schema.")
    p.add_argument("--index-code-domains", action="store_true",
                   help="After apply, refresh PYCODMAS code domains from the NEW Oracle datasource.")
    p.add_argument("--copy-trusted-relationships", action="store_true",
                   help="Optionally copy reviewed relationships from the previous ORBHRM datasource after validating endpoints.")
    p.add_argument("--cleanup-schema-aliases", action="store_true",
                   help="After a successful canonical reindex, delete duplicate metadata/index rows for case-only schema aliases such as ORBHRM. Use only after verifying the canonical orbhrm rows in the UI.")
    p.add_argument("--export-markdown", metavar="PATH",
                   help="Write a human-readable Markdown catalog and exit without DB access.")
    return p


def selected_tables(wave: str) -> set[str]:
    if wave == "all":
        return set(CATALOG["tables"])
    return set(CATALOG["waves"][wave])


def _has_value(value: Any) -> bool:
    return value not in (None, "", [], {})


def render_markdown(path: str) -> None:
    selected = set(CATALOG["tables"])
    lines = [
        "# ORBHRM Hierarchical Annotation Catalog",
        "",
        f"Datasource: `{TARGET['name']}`",
        f"Schema: `{TARGET['schema']}`",
        f"Curated tables: **{len(selected)}**",
        f"Curated/live column targets in catalog: **{len(CATALOG['columns'])}**",
        f"Columns intentionally flagged for review: **{len(REVIEW_REQUIRED)}**",
        "",
        "This document is generated from the executable catalog. The Python file is authoritative.",
        "",
    ]
    wave_for = {t:w for w,ts in CATALOG["waves"].items() for t in ts}
    for table in sorted(selected):
        t = CATALOG["tables"][table]
        lines += [f"## {table}", "", f"**Wave:** {wave_for[table]}", ""]
        for key,label in (
            ("business_description","Business description"),("synonyms","Synonyms"),
            ("grain","Grain"),("semantic_role","Role"),("business_domains","Domains"),
            ("extended_annotation","Extended annotation"),("data_quality_flag","Data-quality flag"),
            ("coverage_note","Coverage note"),("display_label_column","Display label column"),
        ):
            v=t.get(key)
            if _has_value(v):
                if isinstance(v,list): v=", ".join(v)
                lines += [f"**{label}:** {v}", ""]
        lines += ["### Columns", ""]
        for q in sorted(k for k in CATALOG["columns"] if k.startswith(table+".")):
            c=CATALOG["columns"][q]; col=q.split(".",1)[1]
            mark=" ⚠ needs review" if q in REVIEW_REQUIRED else ""
            lines += [f"#### {col}{mark}", ""]
            for key,label in (
                ("business_description","Business description"),("synonyms","Synonyms"),
                ("semantic_role","Role"),("unit","Unit"),("temporal_role","Temporal role"),
                ("value_semantics","Value semantics"),("extended_annotation","Extended annotation"),
                ("data_quality_flag","Data-quality flag"),("coverage_note","Coverage note"),
                ("legacy_annotation","Legacy/current SQL-prompt annotation"),
            ):
                v=c.get(key)
                if _has_value(v):
                    if isinstance(v,(list,dict)): v=json.dumps(v,ensure_ascii=False,sort_keys=True)
                    lines += [f"**{label}:** {v}", ""]
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {path}")


async def assert_metadata_schema(db) -> None:
    required = {
        "table_annotations": {
            "business_description", "synonyms", "grain", "semantic_role", "business_domains",
            "extended_annotation", "display_label_column", "data_quality_flag", "coverage_note",
        },
        "column_annotations": {
            "business_description", "synonyms", "semantic_role", "unit", "temporal_role",
            "value_semantics", "extended_annotation", "data_quality_flag", "coverage_note",
            "data_type", "is_nullable", "is_primary_key", "is_foreign_key", "table_annotation_id",
        },
    }
    for table, needed in required.items():
        cols = set((await db.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema=current_schema() AND table_name=:t"
        ), {"t":table})).scalars().all())
        missing = needed-cols
        if missing:
            raise SystemExit(f"Metadata DB is not migrated: {table} missing {sorted(missing)}. Run alembic upgrade head.")
    if (await db.execute(text("SELECT to_regclass('public.m3_column_embeddings')"))).scalar() is None:
        raise SystemExit("m3_column_embeddings is missing. Run alembic upgrade head first.")


async def assert_target(db) -> dict:
    row=(await db.execute(text(
        "SELECT id,name,tenant_id,engine,default_schema,is_active FROM datasources WHERE id=:id"
    ),{"id":str(DS_UUID)})).mappings().first()
    if row is None:
        raise SystemExit(f"Refusing to run: datasource {DS_UUID} does not exist")
    checks={"name":TARGET["name"],"tenant_id":TARGET["tenant_id"],"engine":TARGET["engine"]}
    for key,expected in checks.items():
        if str(row[key]).casefold()!=str(expected).casefold():
            raise SystemExit(f"Refusing to run: datasource {key}={row[key]!r}; expected {expected!r}")
    if not row["is_active"]:
        raise SystemExit("Refusing to run: target datasource is inactive")
    if row["default_schema"] and str(row["default_schema"]).casefold()!=TARGET["schema"].casefold():
        raise SystemExit(f"Refusing to run: default_schema={row['default_schema']!r}; expected {TARGET['schema']!r}")
    # Exact spelling/casing is load-bearing in PostgreSQL metadata lookups.
    # The canonical metadata namespace MUST match datasource.default_schema.
    if row["default_schema"] and str(row["default_schema"]) != TARGET["schema"]:
        raise SystemExit(
            f"Refusing to run: datasource.default_schema={row['default_schema']!r} but this loader "
            f"targets {TARGET['schema']!r}. PostgreSQL schema_name values are case-sensitive metadata "
            "keys. Edit the loader target or datasource default before continuing."
        )
    return dict(row)


async def introspect_live(db, tables: set[str]) -> dict[str,dict[str,dict]]:
    config=await get_datasource_runtime_config(str(DS_UUID),TARGET["tenant_id"],db)
    live={}; failures=[]
    for table in sorted(tables):
        try:
            raw=await inspect_table_columns(config,TARGET["schema"],table)
        except Exception as exc:
            failures.append(f"{table}: {type(exc).__name__}: {exc}"); continue
        if not raw:
            failures.append(f"{table}: no columns returned"); continue
        live[table]={str(c["name"]).upper():dict(c) for c in raw}
    if failures:
        raise SystemExit("Live Oracle validation failed; NO WRITES performed:\n  - "+"\n  - ".join(failures))
    bad=[]
    for q in CATALOG["columns"]:
        table,column=q.split(".",1)
        if table in tables and column.upper() not in live[table]: bad.append(q)
    for ft,fc,tt,tc,*_ in CATALOG["manual_relationships"]:
        if ft in tables and tt in tables and (fc.upper() not in live[ft] or tc.upper() not in live[tt]):
            bad.append(f"relationship {ft}.{fc}->{tt}.{tc}")
    if bad:
        raise SystemExit("Catalog references missing NEW-Oracle columns; NO WRITES performed:\n  - "+"\n  - ".join(bad))
    return live


def physical_flags(meta: dict) -> dict:
    return {
        "data_type":meta.get("type") or meta.get("data_type"),
        "is_nullable":meta.get("nullable") if "nullable" in meta else meta.get("is_nullable"),
        "is_primary_key":bool(meta.get("primary_key") or meta.get("is_primary_key")),
        "is_foreign_key":bool(meta.get("foreign_key") or meta.get("is_foreign_key")),
    }


async def existing_rows(db, tables: set[str]):
    ts=(await db.execute(select(TableAnnotation).where(
        TableAnnotation.datasource_id==DS_UUID,TableAnnotation.tenant_id==TARGET["tenant_id"],
        TableAnnotation.schema_name==TARGET["schema"],TableAnnotation.table_name.in_(sorted(tables)),
    ))).scalars().all()
    cs=(await db.execute(select(ColumnAnnotation).where(
        ColumnAnnotation.datasource_id==DS_UUID,ColumnAnnotation.tenant_id==TARGET["tenant_id"],
        ColumnAnnotation.schema_name==TARGET["schema"],ColumnAnnotation.table_name.in_(sorted(tables)),
    ))).scalars().all()
    return {r.table_name.upper():r for r in ts},{(r.table_name.upper(),r.column_name.upper()):r for r in cs}


def desired_table(meta:dict)->dict:
    # Current SQL generation still consumes legacy description; retain the reviewed
    # detailed description there while normalized identity stays compact.
    mapping={
        "legacy_description":"description","business_description":"business_description",
        "synonyms":"synonyms","grain":"grain","semantic_role":"semantic_role",
        "business_domains":"business_domains","extended_annotation":"extended_annotation",
        "data_quality_flag":"data_quality_flag","coverage_note":"coverage_note",
    }
    return {dst:meta[src] for src,dst in mapping.items() if src in meta}


def desired_column(meta:dict,physical:dict,qname:str)->dict:
    mapping={
        "legacy_annotation":"annotation","business_description":"business_description",
        "synonyms":"synonyms","semantic_role":"semantic_role","unit":"unit",
        "temporal_role":"temporal_role","value_semantics":"value_semantics",
        "extended_annotation":"extended_annotation","data_quality_flag":"data_quality_flag",
        "coverage_note":"coverage_note",
    }
    out=physical_flags(physical)
    out.update({dst:meta[src] for src,dst in mapping.items() if src in meta})
    out["is_stale"]=False
    out["needs_review"]=qname in REVIEW_REQUIRED
    return out


def merge_changes(row,desired:dict,force:bool)->dict:
    """First load fills the catalog. Later runs preserve nonblank frontend edits unless forced."""
    changes={}
    for key,wanted in desired.items():
        current=getattr(row,key,None) if row is not None else None
        physical = key in {"data_type","is_nullable","is_primary_key","is_foreign_key","is_stale"}
        review_flag = key=="needs_review"
        if row is None or force or physical or review_flag or not _has_value(current):
            if current!=wanted: changes[key]=wanted
    return changes


async def plan(db,live:dict[str,dict[str,dict]],tables:set[str],force:bool):
    trows,crows=await existing_rows(db,tables)
    items=[]
    for table in sorted(tables):
        row=trows.get(table); desired=desired_table(CATALOG["tables"][table])
        changes=merge_changes(row,desired,force)
        items.append(("table",table,None,row,desired,changes))
        for col,physical in sorted(live[table].items()):
            q=f"{table}.{col}"; rowc=crows.get((table,col))
            desiredc=desired_column(CATALOG["columns"].get(q,{}),physical,q)
            changesc=merge_changes(rowc,desiredc,force)
            items.append(("column",table,col,rowc,desiredc,changesc))
    return items


async def apply_plan(db,items,force:bool):
    parent={}; changed_tables=set()
    for kind,table,column,row,desired,changes in items:
        if kind!="table": continue
        if row is None:
            row=TableAnnotation(datasource_id=DS_UUID,tenant_id=TARGET["tenant_id"],schema_name=TARGET["schema"],table_name=table)
            db.add(row)
        for k,v in changes.items(): setattr(row,k,v)
        if force or row.needs_review is None: row.needs_review=False
        row.is_stale=False
        parent[table]=row
        if changes: changed_tables.add(table)
    await db.flush()
    for kind,table,column,row,desired,changes in items:
        if kind!="column": continue
        if row is None:
            row=ColumnAnnotation(datasource_id=DS_UUID,tenant_id=TARGET["tenant_id"],schema_name=TARGET["schema"],table_name=table,column_name=column)
            db.add(row)
        for k,v in changes.items(): setattr(row,k,v)
        row.table_annotation_id=parent[table].id
        if changes: changed_tables.add(table)
    await db.flush()
    # Migration 0018 added this column without ORM mapping in the supplied snapshot.
    for table in sorted(parent):
        label=CATALOG["tables"][table].get("display_label_column")
        if label:
            await db.execute(text(
                "UPDATE table_annotations SET display_label_column=CASE "
                "WHEN :force OR display_label_column IS NULL OR display_label_column='' THEN :label "
                "ELSE display_label_column END WHERE datasource_id=:ds AND tenant_id=:tid AND schema_name=:schema AND table_name=:table"
            ),{"force":force,"label":label,"ds":str(DS_UUID),"tid":TARGET["tenant_id"],"schema":TARGET["schema"],"table":table})
    return changed_tables,parent


async def upsert_manual_relationships(db,tables:set[str],parents):
    created=updated=0
    for ft,fc,tt,tc,rtype,condition in CATALOG["manual_relationships"]:
        if ft not in tables or tt not in tables: continue
        row=(await db.execute(select(TableRelationship).where(
            TableRelationship.datasource_id==DS_UUID,TableRelationship.tenant_id==TARGET["tenant_id"],
            TableRelationship.schema_name==TARGET["schema"],TableRelationship.from_table==ft,
            TableRelationship.from_column==fc,TableRelationship.to_table==tt,TableRelationship.to_column==tc,
        ))).scalars().first()
        if row is None:
            row=TableRelationship(datasource_id=DS_UUID,tenant_id=TARGET["tenant_id"],schema_name=TARGET["schema"],
                from_table=ft,from_column=fc,to_table=tt,to_column=tc,relationship_type=rtype,
                join_condition=condition,is_discovered=False,discovery_method="manual",
                from_table_annotation_id=parents.get(ft).id if parents.get(ft) else None,
                to_table_annotation_id=parents.get(tt).id if parents.get(tt) else None)
            db.add(row); created+=1
        elif row.discovery_method=="manual" and (row.join_condition!=condition or row.relationship_type!=rtype):
            row.join_condition=condition; row.relationship_type=rtype; row.is_discovered=False; updated+=1
    return created,updated


async def copy_trusted_relationships(db,live,tables:set[str],parents):
    src=CATALOG.get("trusted_relationship_source_datasource_id")
    if not src: return 0,0
    rows=(await db.execute(text("""
        SELECT from_table,from_column,to_table,to_column,relationship_type,join_condition,is_discovered,discovery_method
        FROM table_relationships
        WHERE datasource_id=:src AND tenant_id=:tid
          AND lower(schema_name)=lower(:schema)
          AND discovery_method IN ('manual','fk_constraint','value_overlap_verified')
    """),{"src":src,"tid":TARGET["tenant_id"],"schema":TARGET["schema"]})).mappings().all()
    created=skipped=0
    for r in rows:
        ft,fc,tt,tc=(str(r[x]).upper() for x in ("from_table","from_column","to_table","to_column"))
        if ft not in tables or tt not in tables or fc not in live.get(ft,{}) or tc not in live.get(tt,{}):
            skipped+=1; continue
        exists=(await db.execute(select(TableRelationship).where(
            TableRelationship.datasource_id==DS_UUID,TableRelationship.tenant_id==TARGET["tenant_id"],
            TableRelationship.schema_name==TARGET["schema"],TableRelationship.from_table==ft,
            TableRelationship.from_column==fc,TableRelationship.to_table==tt,TableRelationship.to_column==tc,
        ))).scalars().first()
        if exists is not None: skipped+=1; continue
        db.add(TableRelationship(datasource_id=DS_UUID,tenant_id=TARGET["tenant_id"],schema_name=TARGET["schema"],
            from_table=ft,from_column=fc,to_table=tt,to_column=tc,relationship_type=r["relationship_type"],
            join_condition=r["join_condition"],is_discovered=bool(r["is_discovered"]),discovery_method=r["discovery_method"],
            from_table_annotation_id=parents.get(ft).id if parents.get(ft) else None,
            to_table_annotation_id=parents.get(tt).id if parents.get(tt) else None))
        created+=1
    return created,skipped


async def declare_code_source(db,tables:set[str]):
    if "PYCODMAS" not in tables: return "not-in-wave"
    s=CATALOG["code_lookup_source"]
    row=(await db.execute(select(CodeLookupSource).where(
        CodeLookupSource.datasource_id==DS_UUID,CodeLookupSource.tenant_id==TARGET["tenant_id"],
        CodeLookupSource.schema_name==TARGET["schema"],CodeLookupSource.table_name==s["table_name"],
        CodeLookupSource.discriminator_column==s["discriminator_column"],
    ))).scalar_one_or_none()
    if row is None:
        db.add(CodeLookupSource(datasource_id=DS_UUID,tenant_id=TARGET["tenant_id"],schema_name=TARGET["schema"],
                                created_by="orbhrm_hierarchical_annotation_loader",**s)); return "created"
    changed=False
    for k,v in s.items():
        if getattr(row,k)!=v: setattr(row,k,v); changed=True
    return "updated" if changed else "same"


async def schema_alias_counts(db, canonical_schema: str) -> dict[str, dict[str, int]]:
    """Return case-only schema aliases and row counts for the target datasource.

    PostgreSQL text equality is case-sensitive.  Oracle's physical owner is
    conventionally uppercase, while InsightX stores the selected/default schema
    string exactly as configured.  The datasource HR Test DB Dump uses
    ``default_schema='orbhrm'``.  The first version of this loader hard-coded
    ``ORBHRM`` and therefore created a second metadata namespace.  This helper
    makes that collision visible before any cleanup.
    """
    tables = (
        "table_annotations", "column_annotations", "table_relationships",
        "m3_table_embeddings", "m3_column_embeddings", "m3_code_lookup_sources",
        "m3_code_domains",
    )
    out: dict[str, dict[str, int]] = {}
    for table in tables:
        rows = (await db.execute(text(f"""
            SELECT schema_name, COUNT(*)::int AS n
              FROM {table}
             WHERE datasource_id = :ds
               AND tenant_id = :tid
               AND lower(schema_name) = lower(:schema)
             GROUP BY schema_name
             ORDER BY schema_name
        """), {"ds": str(DS_UUID), "tid": TARGET["tenant_id"], "schema": canonical_schema})).mappings().all()
        out[table] = {str(r["schema_name"]): int(r["n"]) for r in rows}
    return out


async def cleanup_case_only_schema_aliases(db, canonical_schema: str) -> dict[str, int]:
    """Delete ONLY case-only duplicate metadata/index namespaces.

    Preconditions are intentionally strict: the canonical schema must have both
    table and column embeddings before aliases are removed.  This protects the
    live NL->SQL path from a cleanup run performed before reindexing.

    Deletion order respects FK relationships:
      embeddings -> code sources/domains -> relationships -> columns -> tables.
    ``column_annotation_id`` cascades column embeddings and table annotation
    links use SET NULL, but explicit embedding deletes keep the operation easy
    to reason about and make the row counts useful diagnostics.
    """
    ready_tables = int((await db.execute(text("""
        SELECT COUNT(*) FROM m3_table_embeddings
         WHERE datasource_id=:ds AND tenant_id=:tid AND schema_name=:schema
    """), {"ds": str(DS_UUID), "tid": TARGET["tenant_id"], "schema": canonical_schema})).scalar() or 0)
    ready_cols = int((await db.execute(text("""
        SELECT COUNT(*) FROM m3_column_embeddings
         WHERE datasource_id=:ds AND tenant_id=:tid AND schema_name=:schema
    """), {"ds": str(DS_UUID), "tid": TARGET["tenant_id"], "schema": canonical_schema})).scalar() or 0)
    if ready_tables <= 0 or ready_cols <= 0:
        raise RuntimeError(
            "Refusing schema-alias cleanup: canonical table/column indexes are not present. "
            "Run with --reindex successfully before --cleanup-schema-aliases."
        )

    aliases = (await db.execute(text("""
        SELECT DISTINCT schema_name
          FROM (
                SELECT schema_name FROM table_annotations
                 WHERE datasource_id=:ds AND tenant_id=:tid
                UNION ALL
                SELECT schema_name FROM column_annotations
                 WHERE datasource_id=:ds AND tenant_id=:tid
                UNION ALL
                SELECT schema_name FROM m3_table_embeddings
                 WHERE datasource_id=:ds AND tenant_id=:tid
                UNION ALL
                SELECT schema_name FROM m3_column_embeddings
                 WHERE datasource_id=:ds AND tenant_id=:tid
               ) s
         WHERE lower(schema_name)=lower(:schema)
           AND schema_name<>:schema
         ORDER BY schema_name
    """), {"ds": str(DS_UUID), "tid": TARGET["tenant_id"], "schema": canonical_schema})).scalars().all()

    deleted = {
        "m3_table_embeddings": 0,
        "m3_column_embeddings": 0,
        "m3_code_lookup_sources": 0,
        "table_relationships": 0,
        "column_annotations": 0,
        "table_annotations": 0,
    }
    for alias in aliases:
        params = {"ds": str(DS_UUID), "tid": TARGET["tenant_id"], "schema": alias}
        for table in (
            "m3_table_embeddings", "m3_column_embeddings", "m3_code_lookup_sources",
            "table_relationships", "column_annotations", "table_annotations",
        ):
            result = await db.execute(text(f"""
                DELETE FROM {table}
                 WHERE datasource_id=:ds AND tenant_id=:tid AND schema_name=:schema
            """), params)
            deleted[table] += int(result.rowcount or 0)
    return deleted


async def run(args)->None:
    if args.export_markdown:
        render_markdown(args.export_markdown); return
    tables=selected_tables(args.wave)
    async with AsyncSessionLocal() as db:
        await assert_metadata_schema(db); ds=await assert_target(db)
        print(f"TARGET VERIFIED: {ds['name']} | {DS_UUID} | tenant={TARGET['tenant_id']} | schema={TARGET['schema']}")
        print(f"DATASOURCE DEFAULT SCHEMA: {ds.get('default_schema')!r}; canonical metadata schema={TARGET['schema']!r}")
        alias_counts = await schema_alias_counts(db, TARGET["schema"])
        print("SCHEMA NAMESPACE COUNTS BEFORE APPLY:", json.dumps(alias_counts, ensure_ascii=False, sort_keys=True))
        print(f"WAVE: {args.wave} | tables={len(tables)}")
        live=await introspect_live(db,tables)
        print(f"LIVE ORACLE VERIFIED: {len(live)} tables; {sum(len(v) for v in live.values())} live columns")
        items=await plan(db,live,tables,args.force_curated)
        changed=[x for x in items if x[5]]
        print(f"ANNOTATION PLAN: {len(tables)} table rows; {sum(len(v) for v in live.values())} column rows; {len(changed)} rows would change")
        review=sum(1 for _,t,c,_,_,_ in items if c and f"{t}.{c}" in REVIEW_REQUIRED)
        print(f"REVIEW FLAGS IN THIS WAVE: {review}")
        for kind,table,column,row,desired,changes in changed:
            target=table+(f".{column}" if column else "")
            print(f"  {kind:6} {target}: {', '.join(changes)}")
        if not args.apply:
            print("\nDRY RUN COMPLETE: no rows changed. Re-run with --apply after review."); return
        try:
            changed_tables,parents=await apply_plan(db,items,args.force_curated)
            rc,ru=await upsert_manual_relationships(db,tables,parents)
            copied=(0,0)
            if args.copy_trusted_relationships: copied=await copy_trusted_relationships(db,live,tables,parents)
            code=await declare_code_source(db,tables)
            from app.modules.nl_query.result_cache import bump_context_version
            version=await bump_context_version(str(DS_UUID),db)
            await db.commit()
        except Exception:
            await db.rollback(); raise
        from app.modules.nl_query.result_cache import get_cache
        get_cache().invalidate_datasource(str(DS_UUID),TARGET["schema"])
        print(f"\nAPPLIED: context_version={version}; changed tables={len(changed_tables)}; manual relationships +{rc}/{ru}; code source={code}")
        if args.copy_trusted_relationships: print(f"copied trusted relationships +{copied[0]}, skipped={copied[1]}")

    if args.reindex:
        async with AsyncSessionLocal() as db:
            from app.core.config import settings
            print("\nREINDEX SETTINGS:")
            print(f"  retrieval_normalized_table_identity_enabled={settings.retrieval_normalized_table_identity_enabled}")
            print(f"  m3_column_index_enabled={settings.m3_column_index_enabled}")
            if not settings.retrieval_normalized_table_identity_enabled:
                print("  WARNING: normalized table identity flag is OFF")
            if not settings.m3_column_index_enabled:
                print("  WARNING: M3 column identity index flag is OFF")
            # index_schema is schema-wide; this is intentional after each wave so
            # all currently annotated tables have coherent shared index provenance.
            from app.modules.nl_query.context_builder import index_schema
            result=await index_schema(str(DS_UUID),TARGET["schema"],TARGET["tenant_id"],db,force=True)
            await db.commit(); print("  index_schema:",json.dumps(result,default=str,ensure_ascii=False))

    if args.index_code_domains:
        async with AsyncSessionLocal() as db:
            from app.modules.code_domains.indexer import index_code_domains
            result=await index_code_domains(str(DS_UUID),TARGET["schema"],TARGET["tenant_id"],db)
            await db.commit(); print("\nCODE-DOMAIN INDEX:",json.dumps(result,default=str,ensure_ascii=False))

    if args.cleanup_schema_aliases:
        if not args.apply:
            raise SystemExit("--cleanup-schema-aliases requires --apply")
        if not args.reindex:
            raise SystemExit("--cleanup-schema-aliases requires --reindex in the same run")
        async with AsyncSessionLocal() as db:
            before = await schema_alias_counts(db, TARGET["schema"])
            aliases = sorted({
                schema
                for counts in before.values()
                for schema in counts
                if schema.casefold() == TARGET["schema"].casefold() and schema != TARGET["schema"]
            })
            deleted = await cleanup_case_only_schema_aliases(db, TARGET["schema"])
            from app.modules.nl_query.result_cache import bump_context_version, get_cache
            version = await bump_context_version(str(DS_UUID), db)
            await db.commit()
            get_cache().invalidate_datasource(str(DS_UUID), TARGET["schema"])

            # AGE is a projection/cache.  Remove stale case-only graph slices too,
            # after the canonical lower-case graph has already been rebuilt by
            # --reindex.  Failure is non-fatal because table_relationships is the
            # authoritative fallback.
            if aliases:
                try:
                    import asyncio as _asyncio
                    from app.core.config import settings as _settings
                    from app.modules.nl_query.schema_graph import purge_schema_graph_sync
                    loop = _asyncio.get_running_loop()
                    sync_url = _settings.database_url.replace("+asyncpg", "")
                    for alias in aliases:
                        await loop.run_in_executor(
                            None, purge_schema_graph_sync, sync_url, str(DS_UUID),
                            TARGET["tenant_id"], alias,
                        )
                except Exception as exc:
                    print(f"WARNING: stale AGE alias purge failed (non-fatal): {type(exc).__name__}: {exc}")

            after = await schema_alias_counts(db, TARGET["schema"])
            print("\nSCHEMA-ALIAS CLEANUP BEFORE:", json.dumps(before, ensure_ascii=False, sort_keys=True))
            print("SCHEMA-ALIAS CLEANUP DELETED:", json.dumps(deleted, ensure_ascii=False, sort_keys=True))
            print("SCHEMA-ALIAS CLEANUP AFTER:", json.dumps(after, ensure_ascii=False, sort_keys=True))
            print(f"context_version={version}")


if __name__=="__main__":
    asyncio.run(run(parser().parse_args()))

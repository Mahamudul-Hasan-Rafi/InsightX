-- 025_relationship_join_condition.sql
-- ───────────────────────────────────
-- Adds an optional, free-text JOIN condition to table_relationships.
--
-- WHY
-- ───
-- A relationship row can only say "A.col = B.col". Legacy schemas routinely
-- join on a DERIVED key instead. ORBHRM's code master is the measured case:
--
--     ORBHRM.PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYATNYER.PYDIVCDE
--     AND PYCODMAS.PYHDRCDE = 'DV'
--
-- The code ('310') is stored WITHOUT its type prefix on the lookup side and
-- WITH it ('DV0310') on the fact side, and the same lookup table serves
-- designations ('DG'), grades ('GR') and divisions ('DV') — so the type
-- predicate is part of the join, not a filter.
--
-- Stored as a plain column pair, that relationship renders in the prompt as
--     PYATNYER.PYDIVCDE = PYCODMAS.PYSOFCDE
-- which matches NOTHING. Worse than no hint at all. With no hint the model
-- was measured flipping between reconstructing the join from the column
-- annotation prose and simply reporting raw codes ("DV0310" instead of
-- "FINTECH") for three of fourteen complex questions.
--
-- join_condition is rendered VERBATIM by context_builder's join block, which
-- already supports a free-text path, so a composite join reaches the model
-- exactly as written here. NULL keeps the existing behaviour: the column pair
-- is rendered as an equality, which is right for an ordinary foreign key.
--
-- Idempotent.

ALTER TABLE table_relationships
    ADD COLUMN IF NOT EXISTS join_condition TEXT;

COMMENT ON COLUMN table_relationships.join_condition IS
    'Optional verbatim JOIN condition for relationships that are not a plain '
    'column equality (composite or derived keys). NULL means from/to columns '
    'join with =.';

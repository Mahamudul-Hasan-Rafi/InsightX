"""
api/scripts/seed_golden_examples.py
────────────────────────────────────
One-off script: seed nl_query_examples with a curated set of
known-correct NL→SQL pairs for one datasource + schema.

Usage:
    .venv/Scripts/python.exe scripts/seed_golden_examples.py \\
        --datasource-id 713582a3-426f-40d9-b849-6dd53296fd30 \\
        --tenant-id InsightX \\
        --schema-name EKYC

Re-running is safe: the script deletes all existing rows for that exact
(datasource_id, tenant_id, schema_name) before inserting, so it replaces
rather than duplicates or accumulates stale entries.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

from app.db.session import AsyncSessionLocal

# Full EKYC training-data export (100 examples) — deliberately spans every
# complexity level from single-table COUNT(*) through nested-subquery
# aggregations and multi-column GROUP BY, so few-shot retrieval has a
# close-enough precedent for whatever complexity the user's question needs.
EXAMPLES: list[tuple[str, str]] = [
    (
        "For each product type, show me how many accounts have been opened and how many "
        "of the applicants under those accounts are already verified.",
        'SELECT acc."productType",COUNT(DISTINCT acc."id") AS total_accounts,\n'
        'SUM(CASE WHEN a."verificationStatus" = \'V\' THEN 1 ELSE 0 END) AS verified_applicants\n'
        'FROM EKYC."account" acc\n'
        'JOIN EKYC."applicant" a\n'
        'ON a."accountId" = acc."id"\n'
        'GROUP BY acc."productType"\n'
        "ORDER BY total_accounts DESC;",
    ),
    (
        "Show me how many applicants belong to each district, based on their present address.",
        'SELECT d."districtName",COUNT(a."id") AS applicant_count\n'
        'FROM EKYC."applicant" a JOIN\n'
        'EKYC."applicant_address" addr ON a."presentAddressId" = addr."id"\n'
        'JOIN EKYC."district" d ON addr."districtCode" = d."districtCode"\n'
        'GROUP BY d."districtName"\n'
        "ORDER BY applicant_count DESC;",
    ),
    (
        "For every branch or agent point, give me the total number of accounts and the "
        "average risk score.",
        'SELECT acc."branchOrAgentPointCode",COUNT(DISTINCT acc."id") AS total_accounts,\n'
        'ROUND(AVG(rg."score"), 2) AS avg_risk_score\n'
        'FROM EKYC."account" acc\n'
        'JOIN EKYC."applicant" a ON a."accountId" = acc."id"\n'
        'JOIN EKYC."risk_grading" rg ON a."riskGradingId" = rg."id"\n'
        'GROUP BY acc."branchOrAgentPointCode"\n'
        "ORDER BY total_accounts DESC;",
    ),
    (
        "List each product with its name and show how many accounts have been opened "
        "against it along with the total maturity amount.",
        'SELECT p."name" AS product_name,p."code" AS product_code,\n'
        'COUNT(acc."id") AS total_accounts,\n'
        'SUM(acc."transactionOrMaturityAmount") AS total_maturity_amount\n'
        'FROM EKYC."product" p\n'
        'JOIN EKYC."account" acc ON acc."productCode" = p."code"\n'
        'GROUP BY p."name", p."code"\n'
        "ORDER BY total_accounts DESC;",
    ),
    (
        "For each branch, tell me the total applicants and how many of them are still "
        "waiting for verification.",
        'SELECT acc."branchOrAgentPointCode",COUNT(a."id") AS total_applicants,'
        'SUM(CASE WHEN a."verificationStatus" = \'P\' THEN 1 ELSE 0 END) AS pending_applicants '
        'FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'GROUP BY acc."branchOrAgentPointCode" ORDER BY total_applicants DESC;',
    ),
    (
        "Show me the number of applicants in each division using their present address.",
        'SELECT dv."divisionName", COUNT(a."id") AS applicant_count FROM '
        'EKYC."applicant" a JOIN EKYC."applicant_address" addr ON '
        'a."presentAddressId" = addr."id" JOIN EKYC."division" dv ON '
        'addr."divisionCode" = dv."divisionCode" GROUP BY dv."divisionName" ORDER '
        "BY applicant_count DESC;",
    ),
    (
        "For each account, show its title and how many nominees have been added by its applicants.",
        'SELECT acc."title" AS account_title,COUNT(n."id") AS nominee_count FROM '
        'EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'JOIN EKYC."nominee" n ON n."applicantId" = a."id" GROUP BY acc."title" '
        "ORDER BY nominee_count DESC;",
    ),
    (
        "Give me the average monthly income of applicants for each product category.",
        'SELECT acc."productCategoryCode",COUNT(a."id") AS applicant_count, '
        'ROUND(AVG(a."monthlyIncome"), 2) AS avg_monthly_income FROM EKYC."account" '
        'acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" WHERE '
        'a."monthlyIncome" IS NOT NULL GROUP BY acc."productCategoryCode" ORDER BY '
        "avg_monthly_income DESC;",
    ),
    (
        "Show me, profession by profession, how many verification attempts were made "
        "and how many of them succeeded.",
        'SELECT a."profession", COUNT(v."id") AS total_attempts,SUM(CASE WHEN '
        'v."status" = \'V\' THEN 1 ELSE 0 END) AS successful_verifications FROM '
        'EKYC."verification_log" v JOIN EKYC."applicant" a ON v."applicantId" = '
        'a."id" GROUP BY a."profession" ORDER BY total_attempts DESC;',
    ),
    (
        "For each branch, break down how many applicants have their sanction "
        "screening approved, pending, or not approved.",
        'SELECT acc."branchOrAgentPointCode",SUM(CASE WHEN ss."status" = \'A\' THEN 1 '
        'ELSE 0 END) AS approved,SUM(CASE WHEN ss."status" = \'P\' THEN 1 ELSE 0 END) '
        'AS pending,SUM(CASE WHEN ss."status" = \'N\' THEN 1 ELSE 0 END) AS '
        'not_approved FROM EKYC."account" acc JOIN EKYC."applicant" a ON '
        'a."accountId" = acc."id" JOIN EKYC."sanction_screening" ss ON '
        'a."sanctionScreeningId" = ss."id" GROUP BY acc."branchOrAgentPointCode" '
        "ORDER BY approved DESC;",
    ),
    (
        "For each product type, show how many applicants used face verification "
        "versus finger verification.",
        'SELECT acc."productType", SUM(CASE WHEN a."verificationType" = \'FACE\' THEN '
        '1 ELSE 0 END) AS face_count, SUM(CASE WHEN a."verificationType" = \'FINGER\' '
        'THEN 1 ELSE 0 END) AS finger_count FROM EKYC."account" acc JOIN '
        'EKYC."applicant" a ON a."accountId" = acc."id" GROUP BY acc."productType" '
        'ORDER BY acc."productType";',
    ),
    (
        "Show me each district along with the average risk score of the applicants living there.",
        'SELECT d."districtName",COUNT(a."id") AS applicant_count, '
        'ROUND(AVG(rg."score"), 2) AS avg_risk_score FROM EKYC."applicant" a JOIN '
        'EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN '
        'EKYC."district" d ON addr."districtCode" = d."districtCode" JOIN '
        'EKYC."risk_grading" rg ON a."riskGradingId" = rg."id" GROUP BY '
        'd."districtName" ORDER BY avg_risk_score DESC;',
    ),
    (
        "How many accounts are there in total?",
        'SELECT COUNT(*) AS total_accounts FROM EKYC."account";',
    ),
    (
        "Count the accounts by their status.",
        'SELECT "status", COUNT(*) AS account_count FROM EKYC."account" GROUP BY "status";',
    ),
    (
        "How many applicants are there for each gender?",
        'SELECT "gender", COUNT(*) AS applicant_count FROM EKYC."applicant" GROUP BY "gender";',
    ),
    (
        "How many accounts were opened today?",
        'SELECT COUNT(*) AS accounts_today FROM EKYC."account" WHERE '
        'TRUNC("createDate") = TRUNC(SYSDATE);',
    ),
    (
        "Show the number of accounts opened for each product type.",
        'SELECT "productType", COUNT(*) AS account_count FROM EKYC."account" GROUP BY "productType";',
    ),
    (
        "How many face verifications and finger verifications were done?",
        'SELECT "verificationType", COUNT(*) AS total FROM EKYC."verification_log" '
        'GROUP BY "verificationType";',
    ),
    (
        "Count how many accounts are single versus joint.",
        'SELECT "type", COUNT(*) AS account_count FROM EKYC."account" GROUP BY "type";',
    ),
    (
        "How many applicants have been verified so far?",
        'SELECT COUNT(*) AS verified_applicants FROM EKYC."applicant" WHERE '
        '"verificationStatus" = \'V\';',
    ),
    (
        "How many applicants used each verification type (face versus finger)?",
        'SELECT "verificationType", COUNT(*) AS applicant_count FROM '
        'EKYC."applicant" GROUP BY "verificationType";',
    ),
    (
        "Count applicants by their onboarding type (self versus assisted).",
        'SELECT "onboardingType", COUNT(*) AS applicant_count FROM EKYC."applicant" '
        'GROUP BY "onboardingType";',
    ),
    (
        "How many applicants are there for each marital status?",
        'SELECT "maritalStatus", COUNT(*) AS applicant_count FROM EKYC."applicant" '
        'GROUP BY "maritalStatus";',
    ),
    (
        "Count the applicants grouped by their religion.",
        'SELECT "religion", COUNT(*) AS applicant_count FROM EKYC."applicant" GROUP BY "religion";',
    ),
    (
        "How many applicants belong to each nationality?",
        'SELECT "nationality", COUNT(*) AS applicant_count FROM EKYC."applicant" '
        'GROUP BY "nationality";',
    ),
    (
        "Count applicants by their operator type.",
        'SELECT "operatorType", COUNT(*) AS applicant_count FROM EKYC."applicant" '
        'GROUP BY "operatorType";',
    ),
    (
        "What is the average monthly income of all applicants?",
        'SELECT ROUND(AVG("monthlyIncome"), 2) AS avg_monthly_income FROM EKYC."applicant";',
    ),
    (
        "Show me the highest, lowest and average monthly income of applicants.",
        'SELECT MAX("monthlyIncome") AS max_income, MIN("monthlyIncome") AS '
        'min_income, ROUND(AVG("monthlyIncome"), 2) AS avg_income FROM '
        'EKYC."applicant";',
    ),
    (
        "How many applicants are there in each profession?",
        'SELECT "profession", COUNT(*) AS applicant_count FROM EKYC."applicant" '
        'GROUP BY "profession" ORDER BY applicant_count DESC;',
    ),
    (
        "Count applicants by their declared source of fund.",
        'SELECT "sourceOfFund", COUNT(*) AS applicant_count FROM EKYC."applicant" '
        'GROUP BY "sourceOfFund" ORDER BY applicant_count DESC;',
    ),
    (
        "Show the number of accounts for each channel code.",
        'SELECT "channelCode", COUNT(*) AS account_count FROM EKYC."account" GROUP BY "channelCode";',
    ),
    (
        "How many accounts are there in each product category?",
        'SELECT "productCategoryCode", COUNT(*) AS account_count FROM '
        'EKYC."account" GROUP BY "productCategoryCode";',
    ),
    (
        "Count the accounts opened against each product code.",
        'SELECT "productCode", COUNT(*) AS account_count FROM EKYC."account" GROUP '
        'BY "productCode" ORDER BY account_count DESC;',
    ),
    (
        "How many accounts have been opened at each branch or agent point?",
        'SELECT "branchOrAgentPointCode", COUNT(*) AS account_count FROM '
        'EKYC."account" GROUP BY "branchOrAgentPointCode" ORDER BY account_count '
        "DESC;",
    ),
    (
        "What is the total transaction or maturity amount across all accounts?",
        'SELECT SUM("transactionOrMaturityAmount") AS total_amount FROM EKYC."account";',
    ),
    (
        "Show the average transaction or maturity amount for each product type.",
        'SELECT "productType", ROUND(AVG("transactionOrMaturityAmount"), 2) AS '
        'avg_amount FROM EKYC."account" GROUP BY "productType";',
    ),
    (
        "Count accounts grouped by their face verification flag.",
        'SELECT "isFaceVerified", COUNT(*) AS account_count FROM EKYC."account" '
        'GROUP BY "isFaceVerified";',
    ),
    (
        "How many accounts were opened in each month?",
        'SELECT TO_CHAR("createDate", \'YYYY-MM\') AS month, COUNT(*) AS '
        'account_count FROM EKYC."account" GROUP BY TO_CHAR("createDate", '
        "'YYYY-MM') ORDER BY month;",
    ),
    (
        "How many applicants were registered in each month?",
        'SELECT TO_CHAR("createDate", \'YYYY-MM\') AS month, COUNT(*) AS '
        'applicant_count FROM EKYC."applicant" GROUP BY TO_CHAR("createDate", '
        "'YYYY-MM') ORDER BY month;",
    ),
    (
        "Count the verification logs by their status.",
        'SELECT "status", COUNT(*) AS log_count FROM EKYC."verification_log" '
        'GROUP BY "status";',
    ),
    (
        "How many verification logs are there for each api type?",
        'SELECT "apiType", COUNT(*) AS log_count FROM EKYC."verification_log" '
        'GROUP BY "apiType" ORDER BY log_count DESC;',
    ),
    (
        "What is the average execution time of the verification logs?",
        'SELECT ROUND(AVG("executionTime"), 3) AS avg_execution_time FROM '
        'EKYC."verification_log";',
    ),
    (
        "Show the slowest and fastest verification execution time.",
        'SELECT MAX("executionTime") AS slowest, MIN("executionTime") AS fastest '
        'FROM EKYC."verification_log";',
    ),
    (
        "How many verification attempts were made in each month?",
        'SELECT TO_CHAR("createDate", \'YYYY-MM\') AS month, COUNT(*) AS log_count '
        'FROM EKYC."verification_log" GROUP BY TO_CHAR("createDate", \'YYYY-MM\') '
        "ORDER BY month;",
    ),
    (
        "Count nominees grouped by their relation.",
        'SELECT "relation", COUNT(*) AS nominee_count FROM EKYC."nominee" GROUP BY '
        '"relation" ORDER BY nominee_count DESC;',
    ),
    (
        "How many nominees are there for each gender?",
        'SELECT "gender", COUNT(*) AS nominee_count FROM EKYC."nominee" GROUP BY "gender";',
    ),
    (
        "Count how many nominees are minors versus adults.",
        'SELECT "isMinor", COUNT(*) AS nominee_count FROM EKYC."nominee" GROUP BY "isMinor";',
    ),
    (
        "What is the average nominee share percentage?",
        'SELECT ROUND(AVG("percentage"), 2) AS avg_percentage FROM EKYC."nominee";',
    ),
    (
        "Count nominees grouped by their document type.",
        'SELECT "docType", COUNT(*) AS nominee_count FROM EKYC."nominee" GROUP BY "docType";',
    ),
    (
        "How many products are there for each status?",
        'SELECT "status", COUNT(*) AS product_count FROM EKYC."product" GROUP BY "status";',
    ),
    (
        "Count products by sub channel (conventional versus islamic).",
        'SELECT "subChannelCode", COUNT(*) AS product_count FROM EKYC."product" '
        'GROUP BY "subChannelCode";',
    ),
    (
        "How many products belong to each category code?",
        'SELECT "categoryCode", COUNT(*) AS product_count FROM EKYC."product" '
        'GROUP BY "categoryCode";',
    ),
    (
        "How many districts are there under each division code?",
        'SELECT "divisionCode", COUNT(*) AS district_count FROM EKYC."district" '
        'GROUP BY "divisionCode" ORDER BY district_count DESC;',
    ),
    (
        "Count the number of upazilas under each district code.",
        'SELECT "districtCode", COUNT(*) AS upazila_count FROM EKYC."upazila" '
        'GROUP BY "districtCode" ORDER BY upazila_count DESC;',
    ),
    (
        "How many unions are there under each upazila code?",
        'SELECT "upazilaCode", COUNT(*) AS union_count FROM EKYC."union" GROUP BY '
        '"upazilaCode" ORDER BY union_count DESC;',
    ),
    (
        "Count the professions available under each channel code.",
        'SELECT "channelCode", COUNT(*) AS profession_count FROM EKYC."profession" '
        'GROUP BY "channelCode";',
    ),
    (
        "Show the total number of risk gradings along with the average, highest and lowest score.",
        'SELECT COUNT(*) AS total_gradings, ROUND(AVG("score"), 2) AS avg_score, '
        'MAX("score") AS max_score, MIN("score") AS min_score FROM '
        'EKYC."risk_grading";',
    ),
    (
        "Count the NID verifications by their status.",
        'SELECT "status", COUNT(*) AS verification_count FROM '
        'EKYC."nid_verification" GROUP BY "status";',
    ),
    (
        "How many NID verifications were done for each verification type?",
        'SELECT "verificationType", COUNT(*) AS verification_count FROM '
        'EKYC."nid_verification" GROUP BY "verificationType";',
    ),
    (
        "Count the users grouped by their status.",
        'SELECT "status", COUNT(*) AS user_count FROM EKYC."user" GROUP BY "status";',
    ),
    (
        "For each division, show how many accounts have been opened, based on the "
        "applicants' present address.",
        'SELECT dv."divisionName", COUNT(DISTINCT acc."id") AS total_accounts FROM '
        'EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" '
        'JOIN EKYC."division" dv ON addr."divisionCode" = dv."divisionCode" GROUP '
        'BY dv."divisionName" ORDER BY total_accounts DESC;',
    ),
    (
        "For each district, give me the total transaction or maturity amount of "
        "accounts, based on the applicants' present address.",
        'SELECT d."districtName", ROUND(SUM(acc."transactionOrMaturityAmount"), 2) '
        'AS total_amount FROM EKYC."account" acc JOIN EKYC."applicant" a ON '
        'a."accountId" = acc."id" JOIN EKYC."applicant_address" addr ON '
        'a."presentAddressId" = addr."id" JOIN EKYC."district" d ON '
        'addr."districtCode" = d."districtCode" GROUP BY d."districtName" ORDER BY '
        "total_amount DESC;",
    ),
    (
        "For each product, show the average monthly income of the applicants who opened it.",
        'SELECT p."name" AS product_name, ROUND(AVG(a."monthlyIncome"), 2) AS '
        'avg_monthly_income FROM EKYC."product" p JOIN EKYC."account" acc ON '
        'acc."productCode" = p."code" JOIN EKYC."applicant" a ON a."accountId" = '
        'acc."id" GROUP BY p."name" ORDER BY avg_monthly_income DESC;',
    ),
    (
        "For each product category, break down how many applicants are verified versus pending.",
        'SELECT acc."productCategoryCode", SUM(CASE WHEN a."verificationStatus" = '
        "'V' THEN 1 ELSE 0 END) AS verified, SUM(CASE WHEN a.\"verificationStatus\" = "
        "'P' THEN 1 ELSE 0 END) AS pending FROM EKYC.\"account\" acc JOIN "
        'EKYC."applicant" a ON a."accountId" = acc."id" GROUP BY '
        'acc."productCategoryCode";',
    ),
    (
        "For each branch, show how many applicants used face verification versus finger verification.",
        'SELECT acc."branchOrAgentPointCode", SUM(CASE WHEN a."verificationType" = '
        "'FACE' THEN 1 ELSE 0 END) AS face_count, SUM(CASE WHEN "
        'a."verificationType" = \'FINGER\' THEN 1 ELSE 0 END) AS finger_count FROM '
        'EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'GROUP BY acc."branchOrAgentPointCode" ORDER BY face_count DESC;',
    ),
    (
        "For each district, count how many nominees have been added by the applicants living there.",
        'SELECT d."districtName", COUNT(n."id") AS nominee_count FROM '
        'EKYC."applicant" a JOIN EKYC."applicant_address" addr ON '
        'a."presentAddressId" = addr."id" JOIN EKYC."district" d ON '
        'addr."districtCode" = d."districtCode" JOIN EKYC."nominee" n ON '
        'n."applicantId" = a."id" GROUP BY d."districtName" ORDER BY nominee_count '
        "DESC;",
    ),
    (
        "For each product type, show the average risk score of its applicants.",
        'SELECT acc."productType", ROUND(AVG(rg."score"), 2) AS avg_risk_score FROM '
        'EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'JOIN EKYC."risk_grading" rg ON a."riskGradingId" = rg."id" GROUP BY '
        'acc."productType" ORDER BY avg_risk_score DESC;',
    ),
    (
        "For each division, show the average risk score of the applicants living there.",
        'SELECT dv."divisionName", ROUND(AVG(rg."score"), 2) AS avg_risk_score FROM '
        'EKYC."applicant" a JOIN EKYC."applicant_address" addr ON '
        'a."presentAddressId" = addr."id" JOIN EKYC."division" dv ON '
        'addr."divisionCode" = dv."divisionCode" JOIN EKYC."risk_grading" rg ON '
        'a."riskGradingId" = rg."id" GROUP BY dv."divisionName" ORDER BY '
        "avg_risk_score DESC;",
    ),
    (
        "Show me the top 5 branches by total maturity amount.",
        'SELECT acc."branchOrAgentPointCode", '
        'ROUND(SUM(acc."transactionOrMaturityAmount"), 2) AS total_amount FROM '
        'EKYC."account" acc GROUP BY acc."branchOrAgentPointCode" ORDER BY '
        "total_amount DESC FETCH FIRST 5 ROWS ONLY;",
    ),
    (
        "For each account title, show how many applicants are attached to it.",
        'SELECT acc."title" AS account_title, COUNT(a."id") AS applicant_count FROM '
        'EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'GROUP BY acc."title" ORDER BY applicant_count DESC;',
    ),
    (
        "For each product, count the distinct branches where it has been opened.",
        'SELECT p."name" AS product_name, COUNT(DISTINCT '
        'acc."branchOrAgentPointCode") AS branch_count FROM EKYC."product" p JOIN '
        'EKYC."account" acc ON acc."productCode" = p."code" GROUP BY p."name" ORDER '
        "BY branch_count DESC;",
    ),
    (
        "List the applicants who have added more than one nominee, along with their nominee count.",
        'SELECT a."name" AS applicant_name, COUNT(n."id") AS nominee_count FROM '
        'EKYC."applicant" a JOIN EKYC."nominee" n ON n."applicantId" = a."id" GROUP '
        'BY a."name" HAVING COUNT(n."id") > 1 ORDER BY nominee_count DESC;',
    ),
    (
        "For each district, count how many applicants are still pending verification.",
        'SELECT d."districtName", SUM(CASE WHEN a."verificationStatus" = \'P\' THEN 1 '
        'ELSE 0 END) AS pending_applicants FROM EKYC."applicant" a JOIN '
        'EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN '
        'EKYC."district" d ON addr."districtCode" = d."districtCode" GROUP BY '
        'd."districtName" ORDER BY pending_applicants DESC;',
    ),
    (
        "For each division, count how many applicants completed face verification.",
        'SELECT dv."divisionName", SUM(CASE WHEN a."verificationType" = \'FACE\' THEN '
        '1 ELSE 0 END) AS face_verified FROM EKYC."applicant" a JOIN '
        'EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN '
        'EKYC."division" dv ON addr."divisionCode" = dv."divisionCode" GROUP BY '
        'dv."divisionName" ORDER BY face_verified DESC;',
    ),
    (
        "Show each profession's display name with the number of applicants in it.",
        'SELECT pr."displayName" AS profession_name, COUNT(DISTINCT a."id") AS '
        'applicant_count FROM EKYC."applicant" a JOIN EKYC."profession" pr ON '
        'a."profession" = pr."code" GROUP BY pr."displayName" ORDER BY '
        "applicant_count DESC;",
    ),
    (
        "For each division, show the number of districts it contains.",
        'SELECT dv."divisionName", COUNT(d."id") AS district_count FROM '
        'EKYC."division" dv JOIN EKYC."district" d ON d."divisionCode" = '
        'dv."divisionCode" GROUP BY dv."divisionName" ORDER BY district_count DESC;',
    ),
    (
        "For each district, show how many upazilas it contains.",
        'SELECT d."districtName", COUNT(u."id") AS upazila_count FROM '
        'EKYC."district" d JOIN EKYC."upazila" u ON u."districtCode" = '
        'd."districtCode" GROUP BY d."districtName" ORDER BY upazila_count DESC;',
    ),
    (
        "Count the nominees who have a guardian, grouped by their relation.",
        'SELECT n."relation", COUNT(*) AS nominee_with_guardian FROM EKYC."nominee" '
        'n JOIN EKYC."nominee_guardian" g ON n."guardianId" = g."id" GROUP BY '
        'n."relation" ORDER BY nominee_with_guardian DESC;',
    ),
    (
        "For each applicant gender, show the average risk score.",
        'SELECT a."gender", ROUND(AVG(rg."score"), 2) AS avg_risk_score FROM '
        'EKYC."applicant" a JOIN EKYC."risk_grading" rg ON a."riskGradingId" = '
        'rg."id" GROUP BY a."gender";',
    ),
    (
        "For each FATCA country of residence, show the total records and how many "
        "of them are US citizens.",
        'SELECT f."countryOfResidence", COUNT(*) AS total_records, SUM(CASE WHEN '
        'f."isUsCitizen" = 1 THEN 1 ELSE 0 END) AS us_citizens FROM EKYC."fatca" f '
        'GROUP BY f."countryOfResidence" ORDER BY total_records DESC;',
    ),
    (
        "For each branch, show the total accounts and the number of distinct applicants.",
        'SELECT acc."branchOrAgentPointCode", COUNT(DISTINCT acc."id") AS '
        'total_accounts, COUNT(DISTINCT a."id") AS total_applicants FROM '
        'EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" '
        'GROUP BY acc."branchOrAgentPointCode" ORDER BY total_accounts DESC;',
    ),
    (
        "For each applicant profession, show the total verification attempts and "
        "how many of them failed.",
        'SELECT a."profession", COUNT(v."id") AS total_attempts, SUM(CASE WHEN '
        'v."status" = \'F\' THEN 1 ELSE 0 END) AS failed_attempts FROM '
        'EKYC."verification_log" v JOIN EKYC."applicant" a ON v."applicantId" = '
        'a."id" GROUP BY a."profession" ORDER BY failed_attempts DESC;',
    ),
    (
        "For each product name, show the minimum and maximum maturity amount.",
        'SELECT p."name" AS product_name, MIN(acc."transactionOrMaturityAmount") AS '
        'min_amount, MAX(acc."transactionOrMaturityAmount") AS max_amount FROM '
        'EKYC."product" p JOIN EKYC."account" acc ON acc."productCode" = p."code" '
        'GROUP BY p."name";',
    ),
    (
        "Show me each applicant with the number of nominees they have added, "
        "listing those with the fewest first.",
        'SELECT a."name" AS applicant_name, COUNT(n."id") AS nominee_count FROM '
        'EKYC."applicant" a LEFT JOIN EKYC."nominee" n ON n."applicantId" = a."id" '
        'GROUP BY a."name" ORDER BY nominee_count ASC FETCH FIRST 20 ROWS ONLY;',
    ),
    (
        "For each channel code, show the total number of accounts and total maturity amount.",
        'SELECT acc."channelCode", COUNT(*) AS total_accounts, '
        'SUM(acc."transactionOrMaturityAmount") AS total_amount FROM EKYC."account" '
        'acc GROUP BY acc."channelCode" ORDER BY total_amount DESC;',
    ),
    (
        "For each product sub channel (conventional or islamic), count how many accounts were opened.",
        'SELECT p."subChannelCode", COUNT(acc."id") AS account_count FROM '
        'EKYC."product" p JOIN EKYC."account" acc ON acc."productCode" = p."code" '
        'GROUP BY p."subChannelCode" ORDER BY account_count DESC;',
    ),
    (
        "Show the top 10 professions by applicant count along with their average income.",
        'SELECT a."profession", COUNT(*) AS applicant_count, '
        'ROUND(AVG(a."monthlyIncome"), 2) AS avg_income FROM EKYC."applicant" a '
        'GROUP BY a."profession" ORDER BY applicant_count DESC FETCH FIRST 10 ROWS '
        "ONLY;",
    ),
    (
        "For each division, show the number of applicants and their average monthly income.",
        'SELECT dv."divisionName", COUNT(a."id") AS applicant_count, '
        'ROUND(AVG(a."monthlyIncome"), 2) AS avg_income FROM EKYC."applicant" a '
        'JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" '
        'JOIN EKYC."division" dv ON addr."divisionCode" = dv."divisionCode" GROUP '
        'BY dv."divisionName" ORDER BY applicant_count DESC;',
    ),
    (
        "For each branch, show the average risk score and how many applicants have a score above 20.",
        'SELECT acc."branchOrAgentPointCode", ROUND(AVG(rg."score"), 2) AS '
        'avg_risk_score, SUM(CASE WHEN rg."score" > 20 THEN 1 ELSE 0 END) AS '
        'high_risk_count FROM EKYC."account" acc JOIN EKYC."applicant" a ON '
        'a."accountId" = acc."id" JOIN EKYC."risk_grading" rg ON a."riskGradingId" '
        '= rg."id" GROUP BY acc."branchOrAgentPointCode" ORDER BY avg_risk_score '
        "DESC;",
    ),
    (
        "Show each account title with the total nominee percentage declared by its applicants.",
        'SELECT acc."title" AS account_title, SUM(n."percentage") AS '
        'total_percentage FROM EKYC."account" acc JOIN EKYC."applicant" a ON '
        'a."accountId" = acc."id" JOIN EKYC."nominee" n ON n."applicantId" = a."id" '
        'GROUP BY acc."title" ORDER BY total_percentage DESC;',
    ),
    (
        "For each product type, show the number of accounts and the number of distinct applicants.",
        'SELECT acc."productType", COUNT(DISTINCT acc."id") AS total_accounts, '
        'COUNT(DISTINCT a."id") AS total_applicants FROM EKYC."account" acc JOIN '
        'EKYC."applicant" a ON a."accountId" = acc."id" GROUP BY acc."productType";',
    ),
    (
        "Count how many applicants live in each division and district combination, "
        "based on their present address.",
        'SELECT dv."divisionName", d."districtName", COUNT(a."id") AS '
        'applicant_count FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr '
        'ON a."presentAddressId" = addr."id" JOIN EKYC."division" dv ON '
        'addr."divisionCode" = dv."divisionCode" JOIN EKYC."district" d ON '
        'addr."districtCode" = d."districtCode" GROUP BY dv."divisionName", '
        'd."districtName" ORDER BY applicant_count DESC;',
    ),
    (
        "Show me the 20 highest risk applicants with their present district and risk score.",
        'SELECT a."name" AS applicant_name, d."districtName", rg."score" AS '
        'risk_score FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr ON '
        'a."presentAddressId" = addr."id" JOIN EKYC."district" d ON '
        'addr."districtCode" = d."districtCode" JOIN EKYC."risk_grading" rg ON '
        'a."riskGradingId" = rg."id" ORDER BY rg."score" DESC FETCH FIRST 20 ROWS '
        "ONLY;",
    ),
    (
        "For each onboarding type, show the total verification attempts and how many succeeded.",
        'SELECT a."onboardingType", COUNT(v."id") AS total_attempts, SUM(CASE WHEN '
        'v."status" = \'V\' THEN 1 ELSE 0 END) AS successful_attempts FROM '
        'EKYC."verification_log" v JOIN EKYC."applicant" a ON v."applicantId" = '
        'a."id" GROUP BY a."onboardingType" ORDER BY total_attempts DESC;',
    ),
    (
        "For each product category, show the number of approved accounts and their "
        "total maturity amount.",
        'SELECT acc."productCategoryCode", COUNT(*) AS approved_accounts, '
        'SUM(acc."transactionOrMaturityAmount") AS total_amount FROM EKYC."account" '
        'acc WHERE acc."status" = \'A\' GROUP BY acc."productCategoryCode" ORDER BY '
        "total_amount DESC;",
    ),
    (
        "For each division, count how many accounts are approved, based on the "
        "applicants' present address.",
        'SELECT dv."divisionName", COUNT(DISTINCT acc."id") AS approved_accounts '
        'FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = '
        'acc."id" JOIN EKYC."applicant_address" addr ON a."presentAddressId" = '
        'addr."id" JOIN EKYC."division" dv ON addr."divisionCode" = '
        'dv."divisionCode" WHERE acc."status" = \'A\' GROUP BY dv."divisionName" '
        "ORDER BY approved_accounts DESC;",
    ),
    (
        "For each product name and sub channel, count how many accounts were opened.",
        'SELECT p."name" AS product_name, p."subChannelCode", COUNT(acc."id") AS '
        'account_count FROM EKYC."product" p JOIN EKYC."account" acc ON '
        'acc."productCode" = p."code" GROUP BY p."name", p."subChannelCode" ORDER '
        "BY account_count DESC;",
    ),
    (
        "List the 20 applicants whose monthly income is above the overall average income.",
        'SELECT a."name" AS applicant_name, a."profession", a."monthlyIncome" FROM '
        'EKYC."applicant" a WHERE a."monthlyIncome" > (SELECT AVG("monthlyIncome") '
        'FROM EKYC."applicant") ORDER BY a."monthlyIncome" DESC FETCH FIRST 20 ROWS '
        "ONLY;",
    ),
    (
        "For each district, show the number of applicants and what percentage they "
        "are of all applicants.",
        'SELECT d."districtName", COUNT(a."id") AS applicant_count, '
        'ROUND(COUNT(a."id") * 100.0 / (SELECT COUNT(*) FROM EKYC."applicant"), 2) '
        'AS percentage FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr '
        'ON a."presentAddressId" = addr."id" JOIN EKYC."district" d ON '
        'addr."districtCode" = d."districtCode" GROUP BY d."districtName" ORDER BY '
        "applicant_count DESC;",
    ),
    (
        "Show me the branches whose total maturity amount is above the average branch total.",
        'SELECT acc."branchOrAgentPointCode", '
        'SUM(acc."transactionOrMaturityAmount") AS total_amount FROM EKYC."account" '
        'acc GROUP BY acc."branchOrAgentPointCode" HAVING '
        'SUM(acc."transactionOrMaturityAmount") > (SELECT AVG(branch_total) FROM '
        '(SELECT SUM("transactionOrMaturityAmount") AS branch_total FROM '
        'EKYC."account" GROUP BY "branchOrAgentPointCode")) ORDER BY total_amount '
        "DESC;",
    ),
]


async def seed(datasource_id: str, tenant_id: str, schema_name: str) -> None:
    ds_uuid = uuid.UUID(datasource_id)   # validates format before touching the DB

    async with AsyncSessionLocal() as db:
        # Replace any existing golden set for this datasource+schema so
        # re-running the script updates in place rather than duplicating.
        await db.execute(
            text("""
                DELETE FROM nl_query_examples
                WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
            """),
            {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name},
        )

        for question, sql in EXAMPLES:
            await db.execute(
                text("""
                    INSERT INTO nl_query_examples
                        (datasource_id, tenant_id, schema_name, question, example_sql)
                    VALUES
                        (:ds_id, :tid, :schema, :question, :sql)
                """),
                {
                    "ds_id":    str(ds_uuid),
                    "tid":      tenant_id,
                    "schema":   schema_name,
                    "question": question,
                    "sql":      sql,
                },
            )
        await db.commit()

    print(f"Seeded {len(EXAMPLES)} golden examples for datasource={datasource_id} schema={schema_name}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasource-id", required=True)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--schema-name", required=True)
    args = parser.parse_args()

    asyncio.run(seed(args.datasource_id, args.tenant_id, args.schema_name))

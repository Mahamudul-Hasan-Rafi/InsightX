"""
scripts/benchmarks/job_schema.py
─────────────────────────────────
Schema + key metadata for the Join Order Benchmark (JOB) over IMDB.

SOURCE: the JOB distribution (github.com/gregrahn/join-order-benchmark —
schema.sql and fkindexes.sql), which mirrors the DDL used in Leis et al.,
"How Good Are Query Optimizers, Really?", PVLDB 9(3), 2015. The data is the
May-2013 IMDB snapshot the paper used (event.cwi.nl/da/job/imdb.tgz).

IMDB as distributed declares PRIMARY KEYs only. Every foreign key below is
the implicit `<thing>_id → <thing>.id` reference the schema is built around
(the same pairs fkindexes.sql indexes). As with TPC-DS they are stored as
`manual` relationships in table_relationships, not as database constraints.

Two self-references (title.episode_of_id, aka_title.episode_of_id → title.id)
are deliberately left out: no JOB query uses them, and a table-to-itself edge
only adds a confusing self-loop to the join-path graph.
"""

from __future__ import annotations

# Table DDL exactly as JOB's schema.sql (column order matters: COPY loads
# the CSVs positionally).
DDL: dict[str, str] = {
    "aka_name": """id integer NOT NULL PRIMARY KEY, person_id integer NOT NULL, name text NOT NULL,
        imdb_index varchar(12), name_pcode_cf varchar(5), name_pcode_nf varchar(5),
        surname_pcode varchar(5), md5sum varchar(32)""",
    "aka_title": """id integer NOT NULL PRIMARY KEY, movie_id integer NOT NULL, title text NOT NULL,
        imdb_index varchar(12), kind_id integer NOT NULL, production_year integer,
        phonetic_code varchar(5), episode_of_id integer, season_nr integer, episode_nr integer,
        note text, md5sum varchar(32)""",
    "cast_info": """id integer NOT NULL PRIMARY KEY, person_id integer NOT NULL, movie_id integer NOT NULL,
        person_role_id integer, note text, nr_order integer, role_id integer NOT NULL""",
    "char_name": """id integer NOT NULL PRIMARY KEY, name text NOT NULL, imdb_index varchar(12),
        imdb_id integer, name_pcode_nf varchar(5), surname_pcode varchar(5), md5sum varchar(32)""",
    "comp_cast_type": "id integer NOT NULL PRIMARY KEY, kind varchar(32) NOT NULL",
    "company_name": """id integer NOT NULL PRIMARY KEY, name text NOT NULL, country_code varchar(255),
        imdb_id integer, name_pcode_nf varchar(5), name_pcode_sf varchar(5), md5sum varchar(32)""",
    "company_type": "id integer NOT NULL PRIMARY KEY, kind varchar(32) NOT NULL",
    "complete_cast": """id integer NOT NULL PRIMARY KEY, movie_id integer, subject_id integer NOT NULL,
        status_id integer NOT NULL""",
    "info_type": "id integer NOT NULL PRIMARY KEY, info varchar(32) NOT NULL",
    "keyword": "id integer NOT NULL PRIMARY KEY, keyword text NOT NULL, phonetic_code varchar(5)",
    "kind_type": "id integer NOT NULL PRIMARY KEY, kind varchar(15) NOT NULL",
    "link_type": "id integer NOT NULL PRIMARY KEY, link varchar(32) NOT NULL",
    "movie_companies": """id integer NOT NULL PRIMARY KEY, movie_id integer NOT NULL,
        company_id integer NOT NULL, company_type_id integer NOT NULL, note text""",
    "movie_info": """id integer NOT NULL PRIMARY KEY, movie_id integer NOT NULL,
        info_type_id integer NOT NULL, info text NOT NULL, note text""",
    "movie_info_idx": """id integer NOT NULL PRIMARY KEY, movie_id integer NOT NULL,
        info_type_id integer NOT NULL, info text NOT NULL, note text""",
    "movie_keyword": "id integer NOT NULL PRIMARY KEY, movie_id integer NOT NULL, keyword_id integer NOT NULL",
    "movie_link": """id integer NOT NULL PRIMARY KEY, movie_id integer NOT NULL,
        linked_movie_id integer NOT NULL, link_type_id integer NOT NULL""",
    "name": """id integer NOT NULL PRIMARY KEY, name text NOT NULL, imdb_index varchar(12),
        imdb_id integer, gender varchar(1), name_pcode_cf varchar(5), name_pcode_nf varchar(5),
        surname_pcode varchar(5), md5sum varchar(32)""",
    "person_info": """id integer NOT NULL PRIMARY KEY, person_id integer NOT NULL,
        info_type_id integer NOT NULL, info text NOT NULL, note text""",
    "role_type": "id integer NOT NULL PRIMARY KEY, role varchar(32) NOT NULL",
    "title": """id integer NOT NULL PRIMARY KEY, title text NOT NULL, imdb_index varchar(12),
        kind_id integer NOT NULL, production_year integer, imdb_id integer, phonetic_code varchar(5),
        episode_of_id integer, season_nr integer, episode_nr integer, series_years varchar(49),
        md5sum varchar(32)""",
}

# (from_table, from_column, to_table, to_column)
FOREIGN_KEYS: list[tuple[str, str, str, str]] = [
    ("aka_name", "person_id", "name", "id"),
    ("aka_title", "movie_id", "title", "id"),
    ("aka_title", "kind_id", "kind_type", "id"),
    ("cast_info", "person_id", "name", "id"),
    ("cast_info", "movie_id", "title", "id"),
    ("cast_info", "person_role_id", "char_name", "id"),
    ("cast_info", "role_id", "role_type", "id"),
    ("complete_cast", "movie_id", "title", "id"),
    ("complete_cast", "subject_id", "comp_cast_type", "id"),
    ("complete_cast", "status_id", "comp_cast_type", "id"),
    ("movie_companies", "movie_id", "title", "id"),
    ("movie_companies", "company_id", "company_name", "id"),
    ("movie_companies", "company_type_id", "company_type", "id"),
    ("movie_info", "movie_id", "title", "id"),
    ("movie_info", "info_type_id", "info_type", "id"),
    ("movie_info_idx", "movie_id", "title", "id"),
    ("movie_info_idx", "info_type_id", "info_type", "id"),
    ("movie_keyword", "movie_id", "title", "id"),
    ("movie_keyword", "keyword_id", "keyword", "id"),
    ("movie_link", "movie_id", "title", "id"),
    ("movie_link", "linked_movie_id", "title", "id"),
    ("movie_link", "link_type_id", "link_type", "id"),
    ("person_info", "person_id", "name", "id"),
    ("person_info", "info_type_id", "info_type", "id"),
    ("title", "kind_id", "kind_type", "id"),
]

# Secondary indexes on the FK columns, as JOB's fkindexes.sql. Without them
# the reference queries on Postgres take minutes each instead of seconds.
FK_INDEXES: list[tuple[str, str]] = sorted({(t, c) for t, c, _, _ in FOREIGN_KEYS})

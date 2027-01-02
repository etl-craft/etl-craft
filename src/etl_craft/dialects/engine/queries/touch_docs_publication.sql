-- The catalog site was published again at its recorded URL.
UPDATE AUD_DOCS_PUBLICATIONS SET LAST_PUBLISHED_AT = CURRENT_TIMESTAMP
WHERE PROJECT_ID=:project_id AND DOCS_PUBLICATION_ID = :docs_publication_id

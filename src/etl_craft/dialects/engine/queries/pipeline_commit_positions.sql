-- Each active pipeline's COMMIT_POSITIONS, read live: pinned definitions leave it out.
SELECT p.PIPELINE_ID AS pipeline_id, p.COMMIT_POSITIONS AS commit_positions
FROM CFG_PIPELINES p
WHERE p.ACTIVE_FLAG = 'Y' AND p.PROJECT_ID=:project_id

# Deploying

Running etl-craft on a machine or under an orchestrator.

- [The project directory](project-layout.md): `etl-craft/`, with the config, SQL files,
  Python scripts, migrations and logs, and how commands find it.
- [Scheduling runs](scheduling.md): etl-craft as the orchestrator, runs started on a schedule, and
  stepping in.
- [Checking a deployment: `doctor` and `setup`](doctor-and-setup.md): every check, and setting up
  or upgrading in one command.
- [Cloning into the warehouse](cloning.md): copying the Engine DB tables into the warehouse
  on its own schedule, `etl-craft clone`, and letting Databricks or Snowflake share them instead.
- [Engine DB setup and upgrades](engine-db.md): `init-db`, `migrate`, and your own migrations.
- [Operations](operations.md): backups, upgrades, logs and watching runs.
- [Troubleshooting a first deployment](troubleshooting.md): the refusals a new install meets, and their fixes.
- [Security](security.md): secrets, least-privilege accounts, and what tasks can do.

- [Controller](controller.md): leadership, submitting active runs, crash recovery and graceful shutdown.

- [Agents and the queue](agents.md): API-only execution, capacity, fencing and controls.

- [Cluster layouts](cluster.md): role images, Compose, Kubernetes and systemd examples.

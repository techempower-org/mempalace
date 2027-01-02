# `mempalace.cli.cmd_kg`

Source: [`mempalace/cli/cmd_kg.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/cli/cmd_kg.py)

## Functions

### `cmd_kg_maintenance`

```python
def cmd_kg_maintenance(args)
```

### `cmd_kg_dedup`

```python
def cmd_kg_dedup(args)
```

``mempalace kg dedup``: merge Drawer vertices of the Postgres/AGE graph that share an id.

A dry run unless ``--yes``. Exit 0 when it ran and nothing keeps the unique index off (a dry run always exits
0), 1 when copies that differ or a half-built index do, 2 without a Postgres DSN or a graph, 3 when writers
kept the tables busy for the whole ``--wait``.

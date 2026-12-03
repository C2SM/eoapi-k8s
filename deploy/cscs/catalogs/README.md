# Collection catalogs

Groups the eoapi-dev STAC collections into a browsable tree, served by the
stac-fastapi-pgstac Catalogs extension (`ENABLE_CATALOGS_EXTENSION` in
`values-cscs-dev.yaml`). The landing page at `/` redirects to the root,
<https://prometheus-dev.c2sm-tds.c2sm.cscs.ch/browser/catalogs/prometheus>.
`/browser/` itself is unchanged and still lists every collection.

- `catalogs.yaml`: the tree: id, title, Markdown description, preview image
  and the ids of the collections in each catalog.
  The loader starts every description but the root's with the catalog's
  total collection count and a one-line note that logins see different
  subsets, so a catalog that looks empty to a visitor still says what it holds.
- `load_catalogs.py`: the SQL generator and its checks.

The extension stores a catalog as a `type: Catalog` row in
`pgstac.collections`, and membership as a `parent_ids` list in each
collection's JSON. Transactions are off on this deployment, so the extension's
write endpoints do not exist; the catalogs are loaded with SQL instead.

## Load or update

Re-run after changing either file, and after importing or deleting
collections: a re-import that rewrites a collection's JSON drops its
`parent_ids`.

```bash
PRIMARY=$(kubectl -n eoapi-dev get pod -o name \
  -l postgres-operator.crunchydata.com/cluster=eoapi,postgres-operator.crunchydata.com/role=master)

kubectl -n eoapi-dev exec "$PRIMARY" -c database -- psql -d eoapi -At -c \
  "select json_agg(json_build_object('id', id, 'title', content->>'title'))
   from pgstac.collections where content->>'type' = 'Collection'" \
  | python3 deploy/cscs/catalogs/load_catalogs.py > /tmp/catalogs.sql

kubectl -n eoapi-dev exec -i "$PRIMARY" -c database -- \
  psql -d eoapi -v ON_ERROR_STOP=1 < /tmp/catalogs.sql
```

The script prints the tree with collection counts to stderr. The SQL is one
transaction: it upserts every catalog, deletes catalogs no longer in
`catalogs.yaml`, and rewrites `parent_ids` on every collection. To try it
without changing anything, replace the final `COMMIT;` with `ROLLBACK;`.

Catalog ids must not match a collection id: both live in the same table, so
the catalog would replace the collection. The script and the SQL both refuse.

## Add or remove collections

The script writes no SQL unless `catalogs.yaml` lists every collection in
pgSTAC exactly once and lists nothing else. After an import it fails and
prints each new collection as `- <id>  # <title>`: paste each line under the
`collections:` of the catalog it belongs in, or add a catalog for it, and run
again. A collection deleted from pgSTAC fails the run until its line is
removed.

## Preview images

Previews are NASA GIBS WMS `GetMap` URLs with a fixed date, so the browser
fetches them straight from GIBS. stac-browser only shows JPEG, PNG, WebP and
GIF previews, not SVG.

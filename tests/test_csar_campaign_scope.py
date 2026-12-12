import ast
import asyncio
import json
import pathlib
import types
import unittest


def load_listener_methods():
    path = pathlib.Path(__file__).resolve().parents[1] / "plugins" / "csar" / "listener.py"
    module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    listener = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "CsarEventListener")
    names = {"_select_campaign", "_is_legacy_owner", "savePersistentData", "getPersistentData"}
    methods = [node for node in listener.body if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
    for method in methods:
        method.decorator_list = []
    cls = ast.ClassDef(name="Listener", bases=[], keywords=[], body=methods, decorator_list=[])
    tree = ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[]))
    namespace = {"Server": object, "json": json, "asyncio": asyncio, "dict_row": object()}
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace["Listener"]


class AsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return False


class Cursor:
    def __init__(self, connection, row=None):
        self.connection = connection
        self.row = row
        self.rows = []

    async def fetchone(self):
        return self.row

    async def execute(self, query, params):
        if "FROM csar_wounded_campaign" in query:
            server, campaign = params
            self.rows = [row for (row_server, row_campaign, _), row in self.connection.campaign_wounded.items()
                         if row_server == server and row_campaign == campaign]
        else:
            (server,) = params
            self.rows = [row for (row_server, _), row in self.connection.legacy_wounded.items()
                         if row_server == server]

    async def fetchall(self):
        return self.rows


class Connection:
    def __init__(self):
        self.owners = {}
        self.current = {}
        self.legacy_imported = {}
        self.legacy_wounded = {}
        self.campaign_wounded = {}

    def transaction(self):
        return AsyncContext(self)

    def cursor(self, **_kwargs):
        return AsyncContext(Cursor(self))

    async def execute(self, query, params):
        query = " ".join(query.split())
        if query.startswith("INSERT INTO csar_campaign_state"):
            columns = query.split("(", 1)[1].split(")", 1)[0].split(",")
            values = query.split("VALUES (", 1)[1].split(")", 1)[0].split(",")
            assert len(columns) == len(values) == len(params)
            server, campaign, _ = params
            owner = self.owners.setdefault(server, campaign)
            self.current[server] = campaign
            imported = self.legacy_imported.get(server, False)
            return Cursor(self, (owner, imported))
        if query.startswith("SELECT legacy_owner FROM csar_campaign_state"):
            (server,) = params
            owner = self.owners.get(server)
            return Cursor(self, (owner,) if owner is not None else None)
        if query.startswith("INSERT INTO csar_wounded_campaign") and "SELECT datestamp" in query:
            campaign, server = params
            for (row_server, unit_id), row in self.legacy_wounded.items():
                if row_server == server:
                    self.campaign_wounded.setdefault((server, campaign, unit_id), row)
            return Cursor(self)
        if query.startswith("UPDATE csar_campaign_state SET legacy_imported"):
            (server,) = params
            self.legacy_imported[server] = True
            return Cursor(self)
        if query.startswith("INSERT INTO csar_wounded"):
            unit_id, coalition, country, pos, coordinates, typename, unitname, playername, ucid, freq, voice, server = params[:12]
            row = {
                "id": unit_id, "coalition": coalition, "country": country, "pos": json.loads(pos),
                "coordinates": coordinates, "typename": typename, "unitname": unitname,
                "playername": playername, "ucid": ucid, "freq": freq, "voice": voice,
            }
            if "csar_wounded_campaign" in query:
                campaign = params[12]
                self.campaign_wounded[(server, campaign, unit_id)] = row
            else:
                self.legacy_wounded[(server, unit_id)] = row
            return Cursor(self)
        if query.startswith("DELETE FROM csar_wounded"):
            if "csar_wounded_campaign" in query:
                server, campaign = params[:2]
                keep = params[2] if len(params) > 2 else []
                for key in list(self.campaign_wounded):
                    if key[0] == server and key[1] == campaign and key[2] not in keep:
                        del self.campaign_wounded[key]
            else:
                server = params[0]
                keep = params[-1] if len(params) > 1 else []
                for key in list(self.legacy_wounded):
                    if key[0] == server and key[1] not in keep:
                        del self.legacy_wounded[key]
            return Cursor(self)
        raise AssertionError(query)


class Pool:
    def __init__(self, connection):
        self.connection_value = connection

    def connection(self):
        return AsyncContext(self.connection_value)


class Server:
    name = "Test Server"

    def __init__(self):
        self.messages = []

    async def send_to_dcs(self, message):
        self.messages.append(message)


class CampaignScopeTest(unittest.IsolatedAsyncioTestCase):
    def test_schema_migration_keeps_legacy_table_key(self):
        root = pathlib.Path(__file__).resolve().parents[1] / "plugins" / "csar" / "db"
        schema = (root / "tables.sql").read_text(encoding="utf-8")
        migration = (root / "update_v3.4.sql").read_text(encoding="utf-8")
        self.assertIn("PRIMARY KEY (id, server_name)", schema)
        self.assertIn("CREATE TABLE IF NOT EXISTS csar_wounded_campaign", schema)
        self.assertIn("CREATE TABLE IF NOT EXISTS csar_wounded_campaign", migration)
        self.assertNotIn("ALTER TABLE csar_wounded", migration)
        self.assertNotIn("DROP CONSTRAINT", migration)

    async def test_migration_and_snapshots_are_campaign_scoped(self):
        connection = Connection()
        server = Server()
        legacy = {"id": "legacy-pilot", "coalition": 2, "country": 2, "pos": {"x": 1},
              "coordinates": "A", "typename": "F-16C_50", "unitname": "Legacy pilot", "freq": 123}
        connection.legacy_wounded[(server.name, legacy["id"])] = legacy
        listener = load_listener_methods()()
        listener.apool = Pool(connection)
        listener.plugin = types.SimpleNamespace(expire_after=None)
        listener.log = types.SimpleNamespace(debug=lambda *_args: None)

        async def resolve_ucid(_conn, _server, _name):
            return None

        listener._resolve_ucid = resolve_ucid
        first = {"campaign": "chevaliers rising"}
        await listener.getPersistentData(server, first)
        self.assertIn((server.name, first["campaign"], legacy["id"]), connection.campaign_wounded)
        self.assertIn((server.name, legacy["id"]), connection.legacy_wounded)
        self.assertEqual(server.messages[-1], {"command": "csarCampaignRestoreComplete", "campaign": first["campaign"]})
        self.assertEqual(server.messages[-2]["campaign"], first["campaign"])

        owner_pilot = {"id": "owner-pilot", "coalition": 2, "country": 2, "pos": {"x": 2},
                       "coordinates": "B", "typename": "A-10C_2", "unitname": "Owner pilot", "freq": 124}
        await listener.savePersistentData(server, {
            "campaign": first["campaign"], "data": json.dumps([legacy, owner_pilot])
        })
        self.assertIn((server.name, first["campaign"], owner_pilot["id"]), connection.campaign_wounded)
        self.assertIn((server.name, owner_pilot["id"]), connection.legacy_wounded)

        second = "rolling thunder"
        wounded = {"id": "new-pilot", "coalition": 2, "country": 2, "pos": {"x": 1},
                   "coordinates": "A", "typename": "F-16C_50", "unitname": "Pilot", "freq": 123}
        await listener.savePersistentData(server, {"campaign": second, "data": json.dumps([wounded])})
        self.assertIn((server.name, second, wounded["id"]), connection.campaign_wounded)
        self.assertIn((server.name, first["campaign"], legacy["id"]), connection.campaign_wounded)
        self.assertIn((server.name, legacy["id"]), connection.legacy_wounded)
        await listener.savePersistentData(server, {"campaign": second, "data": "[]"})
        self.assertNotIn((server.name, second, wounded["id"]), connection.campaign_wounded)
        self.assertIn((server.name, first["campaign"], legacy["id"]), connection.campaign_wounded)
        self.assertIn((server.name, legacy["id"]), connection.legacy_wounded)
        await listener.getPersistentData(server, {"campaign": second})
        self.assertEqual(server.messages[-1], {"command": "csarCampaignRestoreComplete", "campaign": second})
        self.assertEqual(connection.owners[server.name], first["campaign"])

        await listener.getPersistentData(server, {})
        self.assertEqual(server.messages[-1]["command"], "csarUpdatePersistentData")
        self.assertNotIn("campaign", server.messages[-1])
        old_client_pilot = {"id": "old-client-pilot", "coalition": 2, "country": 2, "pos": {"x": 3},
                    "coordinates": "C", "typename": "F-16C_50", "unitname": "Old client", "freq": 125}
        await listener.savePersistentData(server, {"data": json.dumps([old_client_pilot])})
        self.assertIn((server.name, old_client_pilot["id"]), connection.legacy_wounded)
        self.assertNotIn((server.name, "", old_client_pilot["id"]), connection.campaign_wounded)


if __name__ == "__main__":
    unittest.main()
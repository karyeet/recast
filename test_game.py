"""Run with python -m unittest. No internet access or live microphone required."""
import http.client
import json
import threading
import unittest
from io import BytesIO
import zipfile
from unittest.mock import MagicMock, patch
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import sleep
import subprocess

import server
import accounts
import catalog
import duboff
import clipcounts
import zipmetadata
import vp_cache


def archive(*pairs):
    buffer=BytesIO()
    with zipfile.ZipFile(buffer,"w") as z:
        for name,content in pairs:
            z.writestr(name,content)
    return buffer.getvalue()


class GameTests(unittest.TestCase):
    def setUp(self):
        folder = server.scratch(Path(__file__).parent / ".sessions")
        server.WORK = folder.__enter__()
        self.addCleanup(setattr,accounts,"ROOT",accounts.ROOT)
        self.addCleanup(setattr,clipcounts,"ROOT",clipcounts.ROOT)
        self.addCleanup(setattr,vp_cache,"ROOT",vp_cache.ROOT)
        vp_cache.ROOT=server.WORK/"voicerpacks"
        clipcounts.ROOT=server.WORK/"clip-counts"
        accounts.ROOT=server.WORK/"accounts"
        accounts.initialize()
        self.addCleanup(folder.__exit__,None,None,None)
        self.addCleanup(server.ROOMS.clear)
        self.addCleanup(server.DRAFTS.clear)
        self.addCleanup(server.FILES.clear)
        accounts.ATTEMPTS.clear()
        self.http = server.GameServer(("127.0.0.1",0),server.Handler)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.a=self.request(None,"create",name="A")
        first_cookie=self.cookie
        self.b=self.request(self.a,"join",name="B")
        self.b["cookie"]=self.cookie
        self.a["cookie"]=first_cookie

    def request(self, player, op, blob=None, expected=200, cookie="", **data):
        path="/api/"+(player["code"]+"/" if player else "")+op
        headers={"X-Dub":"1"}
        if player:
            headers["X-Player"]=player["key"]
            cookie=player.get("cookie",cookie)
        if cookie:
            headers["Cookie"]=cookie
        body=json.dumps(data)
        if blob:
            headers["X-Meta"]=body
            body=blob
        with closing(http.client.HTTPConnection(*self.http.server_address,timeout=15)) as c:
            c.request("POST",path,body,headers)
            res=c.getresponse()
            self.set_cookie=res.getheader("Set-Cookie","")
            self.cookie=self.set_cookie.split(";")[0]
            result=json.loads(res.read())
            if expected:
                self.assertEqual(res.status, expected, result)
            return result

    def media(self,item,cookie,expected):
        with closing(http.client.HTTPConnection(*self.http.server_address)) as client:
            client.request("GET","/library/"+item,headers={"Cookie":cookie,"Range":"bytes=0-11"})
            response=client.getresponse()
            self.assertEqual(response.status,expected)
            return response.read()

    def raw(self,method,path,headers=None,body=None):
        with closing(http.client.HTTPConnection(*self.http.server_address,timeout=10)) as c:
            c.request(method,path,body=body,headers=headers or {})
            res=c.getresponse()
            return res.status,res.headers,res.read()

    def test_sql_statements_are_static(self):
        # Fail on concatenation, interpolation or other computed SQL in the app.
        import ast
        calls=0
        for path in Path(accounts.__file__).parent.glob("*.py"):
            if path.name.startswith("test_"):
                continue
            tree=ast.parse(path.read_text(encoding="utf8"))
            for node in ast.walk(tree):
                if not isinstance(node,ast.Call) or not isinstance(node.func,ast.Attribute):
                    continue
                if node.func.attr not in ("execute","executemany","executescript"):
                    continue
                calls+=1
                where=f"{path.name}:{node.lineno}"
                self.assertTrue(node.args,where)
                self.assertIsInstance(node.args[0],ast.Constant,where)
                self.assertIsInstance(node.args[0].value,str,where)
                if "?" in node.args[0].value:
                    self.assertEqual(len(node.args),2,where)
        self.assertGreater(calls,0)
        with accounts.database() as db:
            self.assertEqual(db.execute("PRAGMA trusted_schema").fetchone()[0],0)

    def test_upload_space_and_release(self):
        target=server.WORK/"incoming"
        with patch.object(server.shutil,"disk_usage") as usage:
            usage.return_value.free=server.UPLOAD_RESERVE+4
            with self.assertRaises(server.Problem) as low:
                server.receive_upload(BytesIO(b"12345"),target,5)
            self.assertEqual(low.exception.status,507)
            self.assertFalse(target.exists())
            with self.assertRaises(server.Problem):
                server.receive_upload(BytesIO(b"12"),server.WORK/"short",4)
            self.assertEqual(server.PENDING_UPLOAD_BYTES,0)
            def concurrent_read(size):
                with self.assertRaises(server.Problem) as other:
                    server.receive_upload(BytesIO(b"1"),server.WORK/"second",1)
                self.assertEqual(other.exception.status,507)
                return b"1234"
            server.receive_upload(MagicMock(read=concurrent_read),target,4)
            self.assertEqual(target.read_bytes(),b"1234")
            self.assertEqual(server.PENDING_UPLOAD_BYTES,0)

    def test_catalog_url_validation(self):
        for url in ("https://user@gamebanana.com/mods/1","https://gamebanana.com:bad/mods/1",
                    "https://gamebanana.com/invalid path","https://unlisted.invalid/mods/1"):
            with self.assertRaises(catalog.ImportProblem):
                catalog.check_url(url)
        catalog.check_url("https://gamebanana.com/mods/1")

    def test_admin_requires_existing_authenticated_account(self):
        password=server.secrets.token_urlsafe(24)
        for name in ("karyeet","KARYEET"):
            self.request(None,"account/register",username=name,password=password,expected=409)
        outsider=self.request(None,"account/register",username="OtherPlayer",password=password)["user"]
        other=self.cookie
        self.request(None,"account/display-name",cookie=other,accountId=outsider["id"],name="karyeet")
        self.request(None,"account/admin-library",expected=401)
        self.request(None,"account/admin-library",cookie=other,admin=True,name="karyeet",expected=403)
        # Simulate a pre-existing account on the deployment, using only the test database.
        uid=self.request(None,"account/register",username="PriorAccount",password=password)["user"]["id"]
        with accounts.database() as db:
            db.execute("UPDATE users SET name='karyeet' WHERE id=?",(uid,))
        logged=self.request(None,"account/login",username="karyeet",password=password)
        admin=self.cookie
        self.assertTrue(logged["user"]["admin"])
        self.assertTrue(self.request(None,"account/me",cookie=admin)["user"]["admin"])
        data=server.WORK/"fake.wav"
        data.write_bytes(b"RIFFtest")
        for i in range(31):
            accounts.save(data,{outsider["id"]},dict(name="Scene"),str(i),"Voice",dict(start=1,end=2,text="Hi"))
        data=server.WORK/"fake.mp4"
        data.write_bytes(b"movie")
        accounts.save(data,{outsider["id"],uid},dict(name="Scene",duration=3),"31")
        def browse(**kw):
            return self.request(None,"account/admin-library",cookie=admin,**kw)
        first=browse()
        self.assertTrue(first["more"])
        self.assertEqual(len(first["items"]),30)
        self.assertEqual(len(browse(page=1)["items"]),2)
        self.assertEqual(len(browse(kind="video")["items"]),1)
        self.assertEqual(browse(query="missing")["items"],[])
        browse(page=-1,expected=400)
        # Search terms, titles and names with punctuation must round-trip literally.
        title="O'Brien's 90%_cut"
        self.request(None,"account/display-name",cookie=other,accountId=outsider["id"],name=title)
        self.assertEqual(self.request(None,"account/me",cookie=other)["displayName"],title)
        accounts.save(data,{outsider["id"]},dict(name=title,duration=3),"literal")
        for query in ("O'Brien","%_","90%_cut"):
            self.assertEqual([x["title"] for x in browse(query=query)["items"]],[title])
        self.request(None,"account/remove",cookie=other,item=title,expected=404)
        self.assertEqual(len(browse(query=title)["items"]),1)
        self.assertEqual(self.raw("GET","/admin-media/invalid-id",{"Cookie":admin})[0],404)
        accounts.save(data,{None},dict(name="Guest show",duration=3),"32")
        accounts.save(data,{None},dict(name="Guest show"),"32","Voice",dict(start=1,end=2,text="Hi"))
        guests=browse(query="Guest show")["items"]
        self.assertEqual([(x["kind"],x["owners"]) for x in guests],[("video","Guest-only round")])
        guest=guests[0]["id"]
        self.media(guest,admin,404)
        self.media(guest,other,404)
        self.assertEqual(self.raw("GET","/admin-media/"+guest,{"Cookie":other})[0],404)
        accounts.initialize()
        self.assertEqual(self.raw("GET","/admin-media/"+guest,{"Cookie":admin})[2],b"movie")
        item=browse(kind="take",query="otherplayer")["items"][0]
        self.assertEqual(item["owners"],"OtherPlayer")
        self.media(item["id"],admin,404)
        url="/admin-media/"+item["id"]
        for cookie in ("",other):
            self.assertEqual(self.raw("GET",url,{"Cookie":cookie})[0],404)
        status,headers,blob=self.raw("GET",url,{"Cookie":admin,"Range":"bytes=0-3"})
        self.assertEqual((status,blob),(206,b"RIFF"))
        self.assertEqual(self.raw("GET",url,{"Cookie":admin,"Sec-Fetch-Site":"cross-site"})[0],403)
        self.assertIn("no-store",headers["Cache-Control"])
        self.request(None,"account/remove",item=item["id"],cookie=admin,expected=404)
        self.request(None,"account/logout",cookie=admin)
        browse(expected=401)
        self.assertEqual(self.raw("GET",url,{"Cookie":admin})[0],404)

    def test_password_storage_and_rotation(self):
        password=server.secrets.token_urlsafe(24)
        auth=dict(username="PrivateUser",password=password)
        with patch("builtins.print") as logged:
            result=self.request(None,"account/register",**auth)
            first=self.cookie
            self.assertEqual(set(result["user"]),{"id","name"})
            self.assertNotIn(password,json.dumps(result))
            self.assertIn("HttpOnly",self.set_cookie)
            self.assertIn("SameSite=Strict",self.set_cookie)
            self.request(None,"account/register",username="PrivateOther",password=password)
            with accounts.database() as db:
                users=db.execute("SELECT salt,digest FROM users").fetchall()
                self.assertEqual(len({r["salt"] for r in users}),2)
                self.assertEqual(len({r["digest"] for r in users}),2)
                for salt,digest in users:
                    self.assertEqual(len(salt),16)
                    self.assertEqual(digest,accounts.hashlib.scrypt(password.encode(),salt=salt,
                                     n=2**17,r=8,p=1,maxmem=256*1024**2))
                self.assertEqual([r[1] for r in db.execute("PRAGMA table_info(users)")],["id","name","salt","digest"])
            path=accounts.ROOT/"accounts.sqlite3"
            self.assertNotIn(password.encode(),path.read_bytes())
            self.assertNotIn(first.split("=")[1].encode(),path.read_bytes())
            if accounts.os.name=="posix":
                self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.request(None,"account/login",cookie=first,**auth)
            second=self.cookie
            self.assertNotEqual(first,second)
            self.request(None,"account/library",cookie=first,expected=401)
            self.request(None,"account/library",cookie=second)
            with patch.object(accounts,"login",side_effect=RuntimeError(password)):
                result=self.request(None,"account/login",expected=500,**auth)
                self.assertNotIn(password,json.dumps(result))
            self.assertNotIn(password,str(logged.call_args_list))
            self.request(None,"account/logout",cookie=second)
            self.assertIn("Max-Age=0",self.set_cookie)
            self.request(None,"account/library",cookie=second,expected=401)

    def test_display_names_follow_accounts(self):
        credentials=dict(username="NameOne",password=server.secrets.token_urlsafe(20))
        signup=self.request(None,"account/register",**credentials)
        first=self.cookie
        self.assertIsNone(signup["displayName"])
        uid=signup["user"]["id"]
        def save(cookie,name,**data):
            return self.request(None,"account/display-name",cookie=cookie,accountId=uid,name=name,**data)
        save("","No account",expected=401)
        self.assertEqual(save(first,"Sunny Lynx",initial=True)["displayName"],"Sunny Lynx")
        self.assertEqual(save(first,"Neon Whale",initial=True)["displayName"],"Sunny Lynx")
        self.assertEqual(save(first,"  Player   one  ")["displayName"],"Player one")
        for bad in ("  ","x"*25,12,"bad\0name"):
            save(first,bad,expected=400)
        accounts.initialize()
        login=self.request(None,"account/login",**credentials)
        second=self.cookie
        self.assertEqual(login["user"]["name"],"NameOne")
        self.assertEqual(login["displayName"],"Player one")
        save(second,"From another device")
        self.assertEqual(self.request(None,"account/me",cookie=first)["displayName"],"From another device")
        other=self.request(None,"account/register",username="NameTwo",password=credentials["password"])
        alternate=self.cookie
        self.assertIsNone(other["displayName"])
        save(alternate,"Wrong account",expected=409)
        self.assertIsNone(self.request(None,"account/me",cookie=alternate)["displayName"])
        self.request(None,"account/logout",cookie=first)
        save(first,"Signed out",expected=401)
        self.assertIsNone(self.request(None,"account/me",cookie=first)["displayName"])
        self.assertEqual(self.request(None,"account/me",cookie=second)["displayName"],"From another device")

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_display_name_inputs(self):
        subprocess.run(["deno","eval",r"""
        import {setupNames,randomName} from './public/names.js'
        const assert=ok=>{if(!ok)throw Error("Name assertion failed")}
        const storage=new Map()
        Object.defineProperty(globalThis,'localStorage',{value:{
          getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)}})
        const writes=[]
        const home={value:''},pack={value:''}
        const names=setupNames(home,pack,async data=>{
          writes.push(data)
          return {displayName:data.name}
        },error=>{throw error})
        await names.restore(null)
        const initial=home.value
        assert(initial&&initial===pack.value&&initial.length<=24&&storage.size===1)
        await names.restore(null)
        assert(initial===home.value)
        await names.shuffle()
        assert(initial!==home.value&&home.value===pack.value)
        pack.value="Guest edit"
        pack.oninput()
        assert(home.value==="Guest edit"&&writes.length===0)
        await names.restore({id:7})
        assert(writes[0].initial&&writes[0].accountId===7&&home.value===writes[0].name)
        await names.restore({id:8},"Saved name")
        assert(home.value==="Saved name"&&home.value===pack.value)
        home.value="First edit"
        home.oninput()
        const saving=home.onchange()
        pack.value="Next edit"
        pack.oninput()
        await saving
        assert(writes.at(-1).name==="Next edit"&&writes.at(-1).accountId===8)
        assert(await names.forLobby()==="Next edit")
        assert([...storage.values()].join()==="Guest edit")
        await names.restore(null)
        assert(home.value==="Guest edit"&&pack.value==="Guest edit")
        pack.value="   "
        pack.oninput()
        assert(await names.forLobby()==="Guest edit")
        for(let i=0;i<100;i++)assert(randomName().length<=24)
        """],check=True,timeout=10)

    def test_password_minimum(self):
        password=server.secrets.token_urlsafe(6)
        self.assertEqual(len(password),8)
        for action in ("account/register","account/login"):
            self.request(None,action,username="Boundary",password=password[:7],expected=400)
            result=self.request(None,action,username="Boundary",password=password)
            self.assertEqual(result["user"]["name"],"Boundary")

    def test_password_policy_existing_accounts_and_throttle(self):
        short=server.secrets.token_urlsafe(9)
        for password in (short[:7],"1234567890123456","passwordpassword"," "*20,"x"*257):
            self.request(None,"account/register",username="Existing",password=password,expected=400)
        salt=server.secrets.token_bytes(16)
        digest=accounts.hashlib.scrypt(short.encode(),salt=salt,n=2**17,r=8,p=1,maxmem=256*1024**2)
        with accounts.database() as db:
            db.execute("INSERT INTO users(name,salt,digest) VALUES(?,?,?)",("Existing",salt,digest))
        self.request(None,"account/login",username="existing",password=short)
        old=self.cookie
        with patch.object(accounts,"SESSION_LIMIT",1):
            self.request(None,"account/login",username="Existing",password=short)
        active=self.cookie
        self.request(None,"account/library",cookie=old,expected=401)
        with accounts.database() as db:
            db.execute("UPDATE sessions SET expires=0")
        self.request(None,"account/library",cookie=active,expected=401)
        with patch.object(accounts.hashlib,"scrypt",return_value=bytes(64)) as hasher:
            for i in range(10):
                with self.assertRaises(accounts.AccountError) as err:
                    accounts.login(dict(username="existing" if i%2 else "EXISTING",password=short),False,str(i))
                self.assertEqual(err.exception.status,401)
            self.request(None,"account/login",username="Existing",password=short,expected=429)
            self.assertEqual(hasher.call_count,10)
            accounts.ATTEMPTS.clear()
            for i in range(12):
                self.request(None,"account/login",username=f"Tester{i}",password=short,expected=401)
            self.request(None,"account/login",username="Tester13",password=short,expected=429)

    def test_branding_on_home_and_direct_link(self):
        import branding
        from html import escape
        for path in ("/","/index.html","/?room=ABCDE"):
            status,headers,body=self.raw("GET",path)
            self.assertEqual(status,200)
            self.assertEqual(int(headers["Content-Length"]),len(body))
            self.assertEqual(headers["Server"].strip(),branding.PRODUCT)
            self.assertIn("<title>"+escape(branding.GAME_NAME)+" ",body.decode())
            self.assertNotIn('id="brand" content="$name"',body.decode())
            self.assertIn("Dub-Off",body.decode())
        self.assertEqual(branding.display_name("   "),"Recast")
        with self.assertRaises(ValueError):
            branding.display_name("x"*65)

    def test_custom_game_name_without_rebuild(self):
        import sys
        import xml.etree.ElementTree as ET
        name='Voice & "Stage" <Live>'
        result=subprocess.check_output([sys.executable,"-c",
            "import server, catalog, sys; "
            "assert server.Handler.server_version == 'Voice-Stage-Live'; "
            "assert catalog.USER_AGENT.startswith('Voice-Stage-Live/'); "
            "sys.stdout.buffer.write(server.HOME_PAGE)"],
            cwd=server.PUBLIC.parent,env={**server.os.environ,"GAME_NAME":name},timeout=10).decode()
        self.assertIn('content="Voice &amp; &quot;Stage&quot; &lt;Live&gt;"',result)
        self.assertIn('data-download="voice-stage-live.mp4"',result)
        self.assertNotIn("<Live>",result)
        logo=ET.fromstring(result[result.index('<svg '):result.index('</svg>')+6])
        rows=logo.findall('.//text')
        self.assertEqual(len(rows),2)
        self.assertEqual(" ".join("".join(row.itertext()) for row in rows),name.upper())
        start=result.index('<div class="logo">')
        lobby=ET.fromstring(result[start:result.index('</div>',start)+6])
        self.assertEqual("".join(lobby.itertext()),name)

    def test_origin_and_https_cookie(self):
        status,headers,_=self.raw("GET","/")
        self.assertEqual(status,200)
        self.assertIn("script-src 'self'",headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"],"nosniff")
        self.assertNotIn("Python",headers["Server"])
        self.assertEqual(self.raw("GET","/",{"Host":"untrusted.invalid"})[0],403)
        self.assertEqual(self.raw("GET","/.data/accounts.sqlite3")[0],404)
        self.assertEqual(self.raw("GET","/",{"Content-Length":"1"})[0],400)
        self.assertEqual(self.raw("POST","/api/editor/upload",{"X-Dub":"1"},b"file")[0],400)
        self.assertEqual(self.raw("POST","/api/account/me",{"X-Dub":"1","X-Forwarded-Proto":"http"},"{}")[0],403)
        for extra in ({"Origin":"null"},{"Origin":"https://other.invalid"},{"Sec-Fetch-Site":"cross-site"}):
            self.assertEqual(self.raw("POST","/api/account/me",{"X-Dub":"1",**extra},"{}")[0],403)
        self.assertEqual(self.raw("POST","/api/account/me",{},"{}")[0],403)
        self.assertEqual(self.raw("POST","/api/account/me",{"X-Dub":"1"},"[]")[0],400)
        self.assertEqual(self.raw("POST","/api/account/me",{"X-Dub":"1","Transfer-Encoding":"chunked"},"{}")[0],400)
        with self.assertRaises(ValueError):
            server.public_origin("http://dub.example")
        with patch.object(server,"PUBLIC_ORIGIN",server.public_origin("https://dub.example")):
            headers={"X-Dub":"1","Host":"dub.example","Origin":"https://dub.example"}
            self.assertEqual(self.raw("POST","/api/account/me",headers,"{}")[0],403)
            headers.update({"X-Forwarded-Proto":"https","X-Forwarded-For":"192.0.2.12"})
            body=json.dumps(dict(username="SecureCookie",password=server.secrets.token_urlsafe(18)))
            status,response,_=self.raw("POST","/api/account/register",headers,body)
            self.assertEqual(status,200)
            self.assertIn("Strict-Transport-Security",response)
            cookie=response["Set-Cookie"]
            self.assertTrue(cookie.startswith("__Host-dub_session="))
            for attr in ("; Secure","HttpOnly","Path=/","SameSite=Strict"):
                self.assertIn(attr,cookie)
            self.assertNotIn("Domain=",cookie)
            self.assertIn(("auth","192.0.2.12"),accounts.ATTEMPTS)
            headers["Cookie"]=cookie.split(";")[0]
            self.assertEqual(self.raw("POST","/api/account/library",headers,"{}")[0],200)
            headers["Origin"]="http://dub.example"
            self.assertEqual(self.raw("POST","/api/account/me",headers,"{}")[0],403)

    def load_example(self):
        # Tests for an already prepared clip use the bundled editor fixture.
        room=server.ROOMS[self.a["code"]]
        room.example()
        room.rev=0

    def test_lobby_starts_with_shared_cached_suggestions(self):
        with patch.object(duboff,"ROOT",server.WORK/"scenes"), \
             patch.object(catalog,"connect",side_effect=AssertionError("remote request")), \
             patch.object(duboff,"refresh",side_effect=AssertionError("scene download")):
            duboff.ROOT.mkdir()
            rows={}
            for i,title in enumerate(["One","Two","Three","  TWO ","Solo","Silent","Uncached"]):
                key=str(i)
                rows[key]=dict(id=key,title=title,characters=[],durationMs=1000,hasThumb=True,
                               lines=[dict(characterId=str(j)) for j in range({4:1,5:0}.get(i,2))])
                if i!=6:
                    duboff.cached(key).mkdir(parents=True)
            duboff.atomic_json(duboff.ROOT/"index.json",rows)
            vp_cache.ROOT.mkdir()
            (vp_cache.ROOT/"Ab0_y-Z12345.zip").write_bytes(b"cached")
            pack=dict(id="four",title="Four",source=catalog.VP,roleCount=4,lineCount=88,
                      revision="Ab0_y-Z12345",sizeBytes=6,sha256="not public")
            (vp_cache.ROOT/"four.json").write_text(json.dumps(pack))
            host=self.request(None,"create",name="Host")
            state=self.request(host,"state")
            self.assertIsNone(state["clip"])
            self.assertFalse(state["roles"])
            self.assertTrue(state["selecting"])
            options=state["options"]
            self.assertEqual(len(options),4)
            self.assertEqual({x["title"].strip().lower() for x in options},{"one","two","three","four"})
            self.assertTrue(all(x["by"] is None and "sha256" not in x for x in options))
            self.assertEqual(len({x["option"] for x in options}),4)
            guest=self.request(host,"join",name="Guest")
            self.assertEqual(self.request(guest,"state")["options"],options)
            self.request(host,"vote",rev=0,option="current",expected=400)
            first=options[0]["option"]
            self.request(guest,"withdraw",rev=0,option=first,expected=403)
            self.request(guest,"vote",rev=0,option=first)
            state=self.request(host,"withdraw",rev=0,option=first)
            self.assertFalse(state["votes"])
            self.assertEqual(state["options"],options[1:])
            state=self.request(guest,"suggest",rev=0,source="duboff",id="4")
            self.assertEqual(state["options"][0]["by"],guest["me"])
            self.assertEqual(state["options"][1:],options[1:])
            previous=dict(name="Renamed",catalogItem=(catalog.VP,"four"))
            self.assertNotIn("four",[x["id"] for x in server.lobby_suggestions(previous)])

    def test_empty_lobby_catalog_needs_no_demo(self):
        with patch.object(duboff,"ROOT",server.WORK/"missing"), \
             patch.object(duboff,"refresh",side_effect=AssertionError("scene download")):
            host=self.request(None,"create",name="First")
            state=self.request(host,"state")
            self.assertIsNone(state["clip"])
            self.assertEqual(state["options"],[])
            self.assertTrue(state["selecting"])
            self.assertFalse(list(server.ROOMS[host["code"]].folder.iterdir()))

    def test_lobby_media_membership(self):
        self.load_example()
        state=self.request(self.a,"state")
        path="/media/"+state["clip"]["file"]
        def read(cookie="",**extra):
            return self.raw("GET",path,{"Cookie":cookie,"Range":"bytes=0-11",**extra})[0]
        self.assertEqual(read(),404)
        self.assertEqual(read(self.a["cookie"]),206)
        self.assertEqual(read(self.b["cookie"]),206)
        self.assertEqual(read(self.a["cookie"],**{"Sec-Fetch-Site":"cross-site"}),403)
        self.request(None,"create",name="Elsewhere")
        self.assertEqual(read(self.cookie),404)
        self.request(self.a,"kick",id=self.b["me"],rev=0)
        self.assertEqual(read(self.b["cookie"]),404)
        self.request(None,"account/register",username="MediaUser",password=server.secrets.token_urlsafe(20))
        login=self.cookie
        self.a["cookie"]+="; "+login
        self.request(self.a,"attach")
        self.assertEqual(read(self.a["cookie"]),206)
        self.request(None,"account/logout",cookie=login)
        self.assertEqual(read(self.a["cookie"]),404)

    def test_archive_read_guard(self):
        path=server.WORK/"large.zip"
        path.write_bytes(archive(("file.txt","Test")))
        with patch.object(server.packs.PackReader,"max_read",16),self.assertRaises(catalog.ImportProblem):
            server.packs.scan(path,server.WORK/"out")

    def test_zip_folder_padding(self):
        src=server.WORK/"padded.zip"
        src.write_bytes(archive(("Scene /",b""),("Scene /clip.mp4",b"1234ftyp"),
                                ("Scene /voice.ogg",b"OggS"),("Scene /voice.txt",
                                '[data]\ndub_timestamps=[0.5]\ndub_characters=["Voice"]')))
        entries=server.packs.scan(src,server.WORK/"padded")
        self.assertIn("scene/clip.mp4",entries)
        self.assertEqual(server.packs.choice_counts(entries,server.packs.choices(entries)),
                         [dict(roleCount=1,lineCount=1)])
        for extra in (".. /test.txt"," . /.. /test.txt"," /file.txt","scene/voice.txt","a.txt "):
            src.write_bytes(archive(("scene /voice.txt",b"cue"),(extra,b"other")))
            with server.scratch(server.WORK) as folder,self.assertRaises(catalog.ImportProblem):
                server.packs.scan(src,folder/"entries")

    def test_pack_rejection_and_cleanup(self):
        good=("voice.wav",b"RIFF1234WAVE")
        link=zipfile.ZipInfo("link.txt")
        link.external_attr=0o120777<<16
        before=self.request(self.a,"state")["clip"]
        initial=set(server.WORK.rglob("*"))
        for name,data in (("unsafe/../inert.exe",b"foo"),("fake.jpg",b"MZ1234"),("run.txt",b"\x7fELF"),
                          ("../escape.txt",b"x"),("fake.wav",archive(good)),
                          ("voice.WAV",good[1]),(link,b"voice.wav")):
            with self.subTest(name=name):
                self.request(self.a,"pack",archive(good,(name,data)),name="Blocked",rev=0,expected=400)
                self.assertEqual(set(server.WORK.rglob("*")),initial)
                self.assertEqual(self.request(self.a,"state")["clip"],before)
        self.request(self.b,"pack",archive(good),name="Nonhost",rev=0,expected=400)
        manifest=json.dumps([["item/voice.wav",len(good[1])],["item/installer.exe",3]]).encode()
        body=len(manifest).to_bytes(4,"big")+manifest+good[1]+b"MZ"
        self.request(self.a,"pack",body,name="Folder",folder=True,rev=0,expected=400)
        self.assertEqual(set(server.WORK.rglob("*")),initial)

    def test_ignored_members_are_never_opened_or_published(self):
        # Only inert test bytes. Check what the scanner reads and writes, not just the result.
        media=zipfile.ZipInfo("nested/clip.webm")
        media.external_attr=0o100777<<16
        video=b"\x1aE\xdf\xa3media"
        ignored=[("nested/portraits",b""),("extra.EXE",b"MZ"),("dir/run.sh",b"#!"),
                 ("update.ps1.txt",b"unused"),("extra.zip",b"unused"),("run.cmd",b"unused")]
        path=server.WORK/"sample.zip"
        path.write_bytes(archive(*ignored,(media,video)))
        opened=[]
        original=zipfile.ZipFile.open
        def observe(z,item,*args,**kwargs):
            opened.append(item.filename)
            return original(z,item,*args,**kwargs)
        checked=server.WORK/"checked"
        with patch.object(zipfile.ZipFile,"open",observe),patch.object(subprocess,"Popen") as process:
            entries=server.packs.scan(path,checked)
            process.assert_not_called()
        self.assertEqual(opened,["nested/clip.webm"])
        self.assertEqual(list(entries),opened)
        generated=entries[opened[0]][1]
        self.assertEqual(list(checked.iterdir()),[generated])
        self.assertEqual(generated.read_bytes(),video)
        if catalog.os.name=="posix":
            self.assertEqual(generated.stat().st_mode&0o777,0o600)
        self.assertIsNone(server.packs.member(entries,opened[0],"../clip.webm",server.packs.VIDEO))
        self.assertIsNone(server.packs.member(entries,opened[0],"https://example.org/file.webm",server.packs.VIDEO))

    def test_folder_skips_nonmedia_without_losing_alignment(self):
        contents=[("pack/tool.exe",b"MZ1234"),("pack/clip.json",b'{"title":"ok"}'),("pack/portraits",b"")]
        meta=json.dumps([(k,len(b)) for k,b in contents]).encode()
        path=server.WORK/"folder.bin"
        path.write_bytes(len(meta).to_bytes(4,"big")+meta+b"".join(b for _,b in contents))
        entries=server.packs.scan(path,server.WORK/"checked",uploaded=True)
        self.assertEqual(list(entries),["pack/clip.json"])
        self.assertEqual(json.loads(entries["pack/clip.json"][1].read_text()),{"title":"ok"})

    def test_workshop_clip_millisecond_metadata(self):
        video=server.WORK/"clip.webm"
        music=server.WORK/"background.ogg"
        image=server.WORK/"photo.png"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=1.6:rate=10",
                      "-f","lavfi","-i","sine=duration=2","-c:v","libvpx","-c:a","libopus",video)
        server.ffmpeg("-f","lavfi","-i","sine=duration=2","-c:a","libvorbis",music)
        server.ffmpeg("-f","lavfi","-i","color=size=120x120","-frames:v",1,"-threads",1,image)
        doc=dict(title="Pack title",video="clip.webm",backing_audio="background.ogg",duration_ms=2000,
                 characters=[dict(id="c1",name="Actor",portrait="portraits/actor.png",color="#123456")],
                 lines=[dict(start_ms=1234,end_ms=2000,character="c1",text="Gasp",kind="sfx")])
        data=archive(("clip.webm",video.read_bytes()),("clip.json",json.dumps(doc)),("portraits",b""),
                     ("portraits/actor.png",image.read_bytes()),("origin.json","{}"),("irrelevant.exe",b"MZ"),
                     ("background.ogg",music.read_bytes()))
        self.request(self.a,"pack",data,name="1234567",rev=0)
        state=self.request(self.a,"state")
        self.assertEqual(state["clip"]["name"],"Pack title")
        self.assertTrue(state["clip"]["backing"])
        role=state["roles"][0]
        self.assertEqual((role["name"],role["color"]),("Actor","#123456"))
        cue=role["lines"][0]
        self.assertEqual((cue["start"],cue["end"],cue["text"]),(1.234,2,"Gasp"))
        portrait=server.FILES[role["portrait"]]
        self.assertEqual(portrait.read_bytes()[16:24],b"\x00\x00\x00\x60"*2)
        self.request(self.a,"reset",rev=state["rev"])
        self.assertTrue(portrait.exists())

    def test_streaming_file_cleanup(self):
        path=server.WORK/"test.mp4"
        path.write_bytes(b"locked")
        with patch.object(Path,"unlink",side_effect=PermissionError):
            server.discard_temporary(path)
        server.retry_removals()
        self.assertFalse(path.exists())

    def test_pack_ini_with_silent_video(self):
        video=server.WORK/"silent.mp4"
        audio=server.WORK/"line.ogg"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=2:rate=12",
                      "-f","lavfi","-i","anullsrc=d=2","-c:v","libx264","-c:a","aac",video)
        server.ffmpeg("-f","lavfi","-i","sine=duration=0.4","-c:a","libvorbis",audio)
        data=archive(("Scene/dub_video.mp4",video.read_bytes()),("Scene/01_voice.ogg",audio.read_bytes()),
                     ("Scene/01_voice.INI",'[data]\ncaption="Hello!"\ndub_timestamps=[0.5,1.25,7]\ndub_characters=["A","B"]'))
        self.request(self.a,"pack",data,name="Two voices",rev=0)
        state=self.request(self.a,"state")
        self.assertEqual(state["clip"]["packLines"],2)
        cues=[(r["name"],l["start"],l["end"],l["text"]) for r in state["roles"] for l in r["lines"]]
        self.assertEqual(cues,[("A",.5,.9,"Hello!"),("B",1.25,1.65,"Hello!")])
        peaks=state["peaks"]
        self.assertFalse(any(peaks[:10]))
        self.assertTrue(all(peaks[14:21]))
        self.assertFalse(any(peaks[25:29]))
        self.assertTrue(all(peaks[33:39]))
        self.assertFalse(any(peaks[44:]))

    def test_import_pack_and_mix(self):
        video=server.WORK/"scene.mp4"
        audio=server.WORK/"tone.wav"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=2:rate=12","-c:v","libx264",video)
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",audio)
        wav=audio.read_bytes()
        data=archive(("scene.mp4",video.read_bytes()),("_backing_track.wav",wav),("voice.wav",wav),
                     ("voice.txt",'[data]\ndub_timestamps=[0.25]\ndub_characters=["Ava"]\ncaption="Hey!"'))
        self.request(self.a,"pack",data,name="Test",rev=0)
        state=self.request(self.a,"state")
        role=state["roles"][0]
        line=role["lines"][0]
        self.assertEqual((role["name"],line["start"],line["end"]),("Ava",.25,1.25))
        self.assertTrue(state["clip"]["backing"])
        self.choose_current(1)
        self.request(self.a,"claim",rev=1,role=role["id"])
        self.request(self.a,"record",rev=1)
        # Backing ends at 1 s. Only the guide plays from 1 to 1.25 s.
        self.assertTrue(state["peaks"][2])
        self.assertTrue(state["peaks"][28])
        server.ffmpeg("-f","lavfi","-i","anullsrc=d=1",audio)
        self.request(self.a,"take",audio.read_bytes(),offset=0,role=role["id"],line=line["id"],rev=1)
        for _ in range(100):
            result=self.request(self.a,"state")
            if result["phase"]=="ready":
                mixed=server.waveform(server.FILES[result["mix"]])
                self.assertTrue(mixed[2])
                self.assertFalse(any(mixed[27:]))
                return
            sleep(.05)
        self.fail("Backed mix did not finish")

    def test_steam_links_and_folder(self):
        key="1234"
        row=dict(publishedfileid=key,result=1,visibility=0,consumer_app_id=5259730,file_size="256",title="Clip")
        with patch.object(catalog,"fetch",return_value=json.dumps(dict(response=dict(publishedfiledetails=[row])))):
            info=self.request(None,"catalog/info",source="steam",id=key)
            self.assertEqual(info["source"],"5259730")
            self.assertFalse(info["direct"])
            self.request(None,"catalog/info",source="5099290",id=key,expected=400)
            self.request(None,"catalog/info",source="steam",id="../",expected=400)
            folder=server.WORK/"steamapps/workshop/content/5259730"/key
            folder.mkdir(parents=True)
            server.ffmpeg("-f","lavfi","-i","sine=duration=1",folder/"first.wav")
            (folder/"second.wav").write_bytes((folder/"first.wav").read_bytes())
            with patch.dict(catalog.os.environ,DUB_STEAM_LIBRARIES=str(server.WORK)):
                result=self.request(self.a,"pack",source="5259730",id=key,rev=0)
                self.assertEqual(len(result["choices"]),2)
                self.assertEqual(result["choiceCounts"],[dict(roleCount=1,lineCount=1)]*2)
                self.assertEqual(result["counts"],dict(roleCount=1,lineCount=1,perClip=True))
                self.request(self.a,"pack",stage=result["stage"],choice=1,rev=0)
                self.assertIsNone(server.ROOMS[self.a["code"]].staged)
                self.assertEqual(self.request(self.a,"state")["clip"]["name"],Path(result["choices"][1]).stem)

    @patch.object(catalog,"steamcmd_path",return_value=None)
    def test_workshop_without_public_file_stops_after_metadata(self,_cmd):
        for app in catalog.STEAM:
            row=dict(publishedfileid="123",consumer_app_id=int(app),result=1,visibility=0,
                     title="Example",file_size=100,file_url="",hcontent_file="123456")
            metadata=json.dumps(dict(response=dict(publishedfiledetails=[row])))
            with patch.object(catalog,"steam_folder",return_value=None), \
                 patch.object(catalog,"connect",return_value=BytesIO(metadata.encode())) as network, \
                 patch.object(subprocess,"Popen") as launch:
                result=self.request(self.a,"pack",source=app,id="123",rev=0,expected=400)
                self.assertIn("no public download",result["error"])
                network.assert_called_once_with(
                    "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/",
                    {"itemcount":1,"publishedfileids[0]":"123"})
                launch.assert_not_called()

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_bundled_linux_tools(self):
        import speech
        import sys
        for name in ("server.py","public/app.js","public",".tools",".tools/yt-dlp.pyz"):
            self.assertTrue(catalog.os.access(name,catalog.os.R_OK))
            self.assertFalse(catalog.os.access(name,catalog.os.W_OK))
        self.assertTrue(catalog.steamcmd_path())
        self.assertTrue((Path(catalog.steamcmd_path()).parent/"linux32"/"steamcmd").is_file())
        for cmd in (["deno","--version"],[sys.executable,speech.TOOLS/"yt-dlp.pyz","--ignore-config","--version"]):
            self.assertTrue(subprocess.check_output(cmd,timeout=20))
        with server.scratch(server.WORK) as folder:
            events=[]
            def track(label,percent=None,**kw):
                events.append((label,percent))
            result=speech.analyze({"duration":15},folder,speech.TOOLS/"sample-720.mp4",report=track)
            self.assertTrue(result["lines"])
            self.assertTrue(result["peaks"])
            self.assertTrue(any(k=="Extracting audio" and p is not None for k,p in events))
            self.assertIn(("Identifying speakers",100),events)
            self.assertIn(("Transcribing dialogue",100),events)
            self.assertEqual(events[-1][0],"Building waveform")

    def test_steamcmd_item_download_and_validation(self):
        key="3854056748"
        app="5099290"
        voice=server.WORK/"tone.wav"
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",voice)
        content=voice.read_bytes()
        row=dict(publishedfileid=key,consumer_app_id=int(app),result=1,visibility=0,
                 title="Line",file_size=len(content),file_url="")
        metadata=json.dumps(dict(response=dict(publishedfiledetails=[row])))
        folders=[]
        real_popen=subprocess.Popen
        def start(cmd,**kwargs):
            if cmd[0]!="/test/steamcmd.sh":
                return real_popen(cmd,**kwargs)
            self.assertNotIn("+app_update",cmd)
            self.assertEqual(cmd[-7:],["+login","anonymous","+workshop_download_item",app,key,"validate","+quit"])
            target=Path(cmd[cmd.index("+force_install_dir")+1])
            folders.append(target)
            item=target/"steamapps/workshop/content"/app/key
            item.mkdir(parents=True)
            (item/"line.wav").write_bytes(content)
            if len(folders)==1:
                (item/"hidden.ogg").write_bytes(b"MZ")
            job=MagicMock()
            job.__enter__.return_value=job
            job.returncode=0
            job.communicate.return_value=(f"Success. Downloaded item {key} to {item}".encode(),None)
            return job
        with patch.object(catalog,"fetch",return_value=metadata), \
             patch.object(catalog,"steam_folder",return_value=None), \
             patch.object(catalog,"steamcmd_path",return_value="/test/steamcmd.sh"), \
             patch.object(subprocess,"Popen",side_effect=start):
            self.request(self.a,"pack",source=app,id=key,rev=0,expected=400)
            self.assertFalse(folders[0].exists())
            self.request(self.a,"pack",source=app,id=key,rev=0)
            self.assertFalse(folders[1].exists())
            self.assertEqual(self.request(self.a,"state")["clip"]["name"],"Line")

    def test_failed_automatic_workshop_import_then_manual_zip(self):
        row=dict(publishedfileid="3839400003",consumer_app_id=5099290,result=1,visibility=0,
                 title="Workshop clip",file_size=1024,file_url="")
        metadata=json.dumps(dict(response=dict(publishedfiledetails=[row])))
        before=self.request(self.a,"state")
        with patch.object(catalog,"fetch",return_value=metadata), \
             patch.object(catalog,"steam_folder",return_value=None), \
             patch.object(catalog,"gg_lookup",return_value=None) as gg, \
             patch.object(catalog,"steamcmd_path",return_value="/test/steamcmd.sh"), \
             patch.object(catalog,"fetch_workshop",side_effect=catalog.ImportProblem("Unavailable",403)) as cmd:
            result=self.request(self.a,"pack",source="5099290",id=row["publishedfileid"],rev=0,provider="auto",expected=502)
            self.assertEqual(result["error"],"Automatic download failed. Please import the ZIP manually.")
            self.assertEqual(self.request(self.a,"state")["clip"],before["clip"])
            video=server.WORK/"scene.mp4"
            server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=2:rate=12","-c:v","libx264",video)
            invalid=self.request(self.a,"pack",archive(("scene.mp4",video.read_bytes())),
                                 name=row["title"],rev=0,expected=400)
            self.assertIn("timed dialogue",invalid["error"])
            self.assertEqual(self.request(self.a,"state")["clip"],before["clip"])
            script=dict(video="scene.mp4",lines=[dict(start=0,end=1,role="Actor",text="Hello")])
            pack=archive(("scene.mp4",video.read_bytes()),("clip.json",json.dumps(script)))
            self.request(self.a,"pack",pack,name=row["title"],rev=0)
            self.assertEqual(self.request(self.a,"state")["clip"]["name"],row["title"])
            gg.assert_called_once_with("5099290",row["publishedfileid"])
            cmd.assert_not_called()

    def test_ggnetwork_checked_import(self):
        row=dict(publishedfileid="3839400003",consumer_app_id=5099290,result=1,visibility=0,
                 title="Workshop demo",file_size=1024,file_url="")
        metadata=json.dumps(dict(response=dict(publishedfiledetails=[row])))
        clip=server.WORK/"clip.webm"
        sound=server.WORK/"backing.ogg"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=2:rate=10","-c:v","libvpx",clip)
        server.ffmpeg("-f","lavfi","-i","sine=duration=2","-c:a","libvorbis",sound)
        files=[("clip.webm",clip.read_bytes()),("backing.ogg",sound.read_bytes()),
               ("clip.json",'{"characters":[{"id":"a","name":"Actor"}],"lines":[{"characterId":"a","start":0,"end":1,"text":"Line"}]}')]
        def fetch(url,data=None):
            if data:
                self.assertEqual(url,"https://api.ggntw.com/steam.request")
                self.assertEqual(json.loads(data),{"url":"https://steamcommunity.com/sharedfiles/filedetails/?id=3839400003"})
                return BytesIO(b'{"game":5099290,"result":1,"url":"https://cdn.ggntw.com/file.zip"}')
            self.assertEqual(url,"https://cdn.ggntw.com/file.zip")
            buf=archive(*files)
            response=BytesIO(buf)
            response.headers={"Content-Length":str(len(buf))}
            return response
        with patch.object(catalog,"fetch",return_value=metadata), \
             patch.object(catalog,"gg_open",side_effect=fetch), \
             patch.object(catalog,"fetch_workshop") as cmd:
            params=dict(source="5099290",id="3839400003",rev=0)
            files.append(("hidden.ogg",b"MZ"))
            self.request(self.a,"pack",provider="auto",expected=400,**params)
            self.assertEqual(self.request(self.a,"state")["rev"],0)
            files[-1]=("hidden.exe",b"MZ")
            self.request(self.a,"pack",provider="ggnetwork",**params)
            state=self.request(self.a,"state")
            self.assertEqual(state["roles"][0]["name"],"Actor")
            self.assertTrue(state["clip"]["backing"])
            cmd.assert_not_called()

    def test_automatic_import_skips_steamcmd_and_checks_hosts(self):
        info={"title":"Clip"}
        with patch.object(catalog,"steam_info",return_value=(info,"",1024,"")), \
             patch.object(catalog,"steam_folder",return_value=None), \
             patch.object(catalog,"steamcmd_path",return_value="/test/steamcmd.sh"), \
             patch.object(catalog,"fetch_workshop",return_value=server.WORK) as cmd, \
             patch.object(catalog,"gg_open",side_effect=lambda *args:BytesIO(b'{"result":3,"game":5099290}')):
            with self.assertRaises(catalog.ImportProblem):
                catalog.steam_download("5099290","3839400003",server.WORK,"auto")
            cmd.assert_not_called()
            with self.assertRaises(catalog.ImportProblem):
                catalog.steam_download("5099290","123",server.WORK,"ggnetwork")
            cmd.assert_not_called()
        for url in ("http://ggntw.com/a","https://ggntw.com.local/a","https://ggntw.com:81/a",
                    "https://127.0.0.1/a","https://other@ggntw.com/a","https://ggntw.com@localhost/a"):
            with self.assertRaises(catalog.ImportProblem):
                catalog.GGRedirects().redirect_request(None,None,302,"",{},url)
        with patch.object(catalog,"gg_open",return_value=BytesIO(b'{"game":5259730,"result":1,"url":"https://cdn.ggntw.com/pack"}')):
            with self.assertRaises(catalog.ImportProblem):
                catalog.gg_lookup("5099290","123")

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_interrupted_mic_preserves_previous_take(self):
        subprocess.run(["deno","eval",r"""
        import {Session} from './public/media.js'
        const check=(ok,why)=>{if(!ok)throw Error(why)}
        let track,fail=false
        Object.defineProperty(globalThis,'localStorage',{value:{getItem(){return null}}})
        Object.defineProperty(navigator,'mediaDevices',{value:{
          async getUserMedia(){
            track={readyState:'live',stop(){this.readyState='ended'}}
            return {getTracks:()=>[track],getAudioTracks:()=>[track]}
          }
        }})
        globalThis.MediaRecorder=class{
          state='inactive'
          start(){this.state='recording'}
          stop(){
            this.state='inactive'
            this.ondataavailable({data:new Blob(['voice'])})
            this.onstop()
          }
        }
        const screen={time:0,ended:true,cue(){},stop(){},play(){if(fail)track.stop()}}
        globalThis.setTimeout=cb=>queueMicrotask(cb)
        const s=new Session(screen,()=>{})
        await s.run('record')
        const take=s.blob, url=s.url
        check(take?.size&&track.readyState==='ended','first take')
        fail=true
        let error
        try{await s.run('record')}catch(e){error=e}
        check(error?.message.includes('disconnected'),'lost microphone')
        check(s.mode==='idle'&&s.blob===take&&s.url===url,'lost previous take')
        s.dispose()
        """],check=True,timeout=10)

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_mic_gain_and_premiere_drift(self):
        subprocess.run(["deno","eval",r"""
        import {Screen,micInput,micVolume} from './public/media.js'
        const assert=(ok,message)=>{if(!ok)throw Error(message)}
        let volume=null
        Object.defineProperty(globalThis,'localStorage',{value:{getItem(){return volume}}})
        assert(micVolume()===100,'unity gain')
        volume='0'
        assert(micVolume()===0,'mute')
        volume='350'
        const node={connect(){},disconnect(){}}
        const gain={...node,gain:{value:1}}
        const meter={...node,getFloatTimeDomainData(data){data.fill(.1*gain.gain.value)}}
        const input=micInput({createMediaStreamSource:()=>node,createGain:()=>gain,createAnalyser:()=>meter},{})
        assert(gain.gain.value===2&&Math.abs(input.level()-.2)<.001,'gain and meter')
        input.close()
        let now=0
        const video={currentTime:0,play(){now=.1},pause(){this.paused=true}}
        globalThis.document={createElement:()=>video}
        globalThis.setTimeout=cb=>queueMicrotask(cb)
        const player=new Screen({replaceChildren(){}},{duration:3,file:'test.mp4'})
        const samples=[]
        await player.premiere(()=>now,t=>{
          samples.push([video.playbackRate,t])
          now=now===.1?1:3
        })
        assert(samples[0][0]>1&&samples[0][0]<=1.05,'gentle catch up')
        assert(samples[1][1]===1&&samples[2][1]===3,'resync and finish')
        assert(video.paused&&video.playbackRate===1,'cleanup')
        """],check=True,timeout=10)

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_preview_seeking(self):
        subprocess.run(["deno","eval",r"""
        import {Screen,Session} from './public/media.js'
        const assert=ok=>{if(!ok)throw Error("Preview assertion failed")}
        const video={readyState:4,currentTime:0,pause(){this.paused=true},play(){this.paused=false}}
        globalThis.document={createElement:()=>video}
        const screen=new Screen({replaceChildren(){}},{duration:83.4,file:'test.mp4'})
        const session=new Session(screen,()=>{})
        const start=async t=>{
          const done=session.run('preview',t)
          await new Promise(resolve=>setTimeout(resolve,5))
          assert(!video.muted&&!video.paused&&video.currentTime===t)
          video.currentTime=45
          session.cancel()
          await done
          assert(video.paused&&video.currentTime===45)
        }
        await start(13)
        await start(screen.time)
        screen.range(5,8)
        await screen.cue()
        assert(video.muted&&video.currentTime===5&&screen.duration===3)
        """],check=True,timeout=10)

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_workshop_browser_helpers(self):
        subprocess.run(["deno","eval",r"""
        import {workshopLink,manifestDexUrl} from './public/workshop.js'
        const assert=(v)=>{if(!v)throw Error('Check failed')}
        assert(manifestDexUrl("3839400003")==="https://manifestdex.com/workshop/downloader/3839400003")
        assert(workshopLink(new URL(manifestDexUrl("3841577662")))==="3841577662")
        let rejected=false
        try{manifestDexUrl("../other")}catch{rejected=true}
        assert(rejected)
        for(const link of ['https://manifestdex.com/workshop/downloader/123',
                'https://ggntw.com/steam/123','https://steamcommunity.com/sharedfiles/filedetails/?id=123']){
          assert(workshopLink(new URL(link))==='123')
        }
        assert(!workshopLink(new URL('https://manifestdex.com.example.org/workshop/downloader/123')))
        """],check=True,timeout=10)

    def test_dub_party_excluded_from_search(self):
        def search(source,query,page,period):
            self.assertIn(source,catalog.STEAM)
            self.assertEqual(query,"example")
            return [{"source":source}],False
        with patch.object(catalog,"page_items",side_effect=search) as lookup:
            results=self.request(None,"catalog/search",query="example",source="workshops")
            self.assertEqual(lookup.call_count,1)
            self.assertEqual(results["items"],[{"source":"5099290"}])
            self.request(None,"catalog/search",source="5259730",expected=400)
            self.request(None,"catalog/search",source="all",page=2,remaining=["5259730"],expected=400)
            self.assertEqual(lookup.call_count,1)

    def test_dub_party_search_toggle_without_restart(self):
        config=server.WORK/"catalog.json"
        def lookup(source,query,page,period):
            return [{"source":source}],True
        with patch.object(catalog,"CATALOG_CONFIG",config),patch.object(catalog,"page_items",side_effect=lookup):
            for value in ("false","true","false","invalid"):
                config.write_text('{"dubPartySearch":'+value+'}')
                enabled=value=="true"
                workshops=self.request(None,"catalog/sources")["workshops"]
                self.assertEqual("5259730" in workshops,enabled)
                for source in ("all","workshops"):
                    results=self.request(None,"catalog/search",source=source)
                    self.assertEqual("5259730" in results["nextSources"],enabled)
                    self.assertEqual(any(x["source"]=="5259730" for x in results["items"]),enabled)
                self.request(None,"catalog/search",source="5259730",expected=200 if enabled else 400)

    def test_counts_stay_with_the_source_and_file(self):
        counts=dict(roleCount=5,lineCount=7)
        clipcounts.remember("choicervoicer","sheldon-702995",counts,"v1")
        self.assertEqual(clipcounts.enrich(dict(id="sheldon-702995",source="choicervoicer",revision="v1"))["lineCount"],7)
        self.assertNotIn("roleCount",clipcounts.enrich(dict(id="sheldon-702995",source="choicervoicer",revision="v2")))
        self.assertNotIn("roleCount",clipcounts.enrich(dict(id="702995",source="gamebanana")))
        clipcounts.remember("gamebanana","702995",counts,"1")
        info=clipcounts.details("gamebanana","702995",dict(files=[dict(id="1"),dict(id="2")]))
        self.assertNotIn("lineCount",info)
        self.assertEqual(info["files"][0]["roleCount"],5)
        self.assertNotIn("lineCount",info["files"][1])
        self.assertEqual(catalog.workshop_counts(dict(tags=[dict(tag="Lines EN"),dict(tag="4 Roles")])),dict(roleCount=4))
        self.assertEqual(catalog.workshop_counts(dict(tags=[dict(tag="1 Role"),dict(tag="7 Lines")])),dict(roleCount=1,lineCount=7))

    def test_zip_counts_read_only_sidecars(self):
        data=BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            z.writestr("dub_video.ogv",b"OggS"+b"x"*140000)
            z.writestr("line.ogg",b"OggS"+b"y"*65000)
            z.writestr("bad.exe",b"MZ"+b"z"*10000)
            entry=zipfile.ZipInfo("line.ini")
            entry.compress_type=zipfile.ZIP_DEFLATED
            entry.extra=b"\x42\x42\x02\x00aa"
            z.writestr(entry,'[data]\ndub_timestamps=[0.1,1.2,2.3]\ndub_characters=["A","B","A"]')
        raw=data.getvalue()
        with zipfile.ZipFile(BytesIO(raw)) as z:
            start=z.getinfo("line.ini").header_offset
        reads=[]
        def response(value):
            first,last=value.removeprefix("bytes=").split("-")
            a,b=(int(first),int(last)) if first else (len(raw)-int(last),len(raw)-1)
            reads.append((a,b))
            self.assertGreaterEqual(a,start)
            r=BytesIO(raw[a:b+1])
            r.status=206
            r.headers={"Content-Range":f"bytes {a}-{b}/{len(raw)}"}
            r.url="https://files.gamebanana.com/mods/sample.zip"
            return r
        with patch.object(zipmetadata,"build_opener") as opener, \
             patch.object(zipmetadata.http.client,"HTTPSConnection") as conn, \
             patch.object(zipmetadata.time,"sleep"):
            opener.return_value.open.side_effect=lambda req,timeout:response(req.get_header("Range"))
            client=conn.return_value
            client.getresponse.side_effect=lambda:response(client.request.call_args.kwargs["headers"]["Range"])
            with server.scratch(server.WORK) as temp:
                result=zipmetadata.counts("https://gamebanana.com/dl/1234",temp)
                self.assertEqual(result,[dict(roleCount=2,lineCount=3)])
                self.assertEqual([x.suffix for x in temp.iterdir()],[".ini"])
        self.assertEqual(len(reads),4)
        self.assertLess(sum(b-a+1 for a,b in reads),1024)

    def test_no_full_download_when_ranges_unsupported(self):
        for status,value in [(200,""),(206,"bytes 0-21/1000"),(206,"bytes 978-999/1000")]:
            response=MagicMock()
            response.status=status
            response.url="https://files.gamebanana.com/mods/sample.zip"
            response.headers={"Content-Range":value}
            response.read.return_value=b"short"
            with patch.object(zipmetadata,"build_opener") as opener:
                opener.return_value.open.return_value=response
                remote=zipmetadata.Ranges(response.url)
                with self.assertRaises(catalog.ImportProblem):
                    remote.read(None,22)
                remote.close()
                if value!="bytes 978-999/1000":
                    response.read.assert_not_called()
        with self.assertRaises(catalog.ImportProblem):
            zipmetadata.Ranges("https://example.invalid/packs/bad.zip")

    def test_metadata_jobs_and_existing_pack_cache(self):
        item=dict(id="alpha",source="choicervoicer",revision="now",download="https://gamebanana.com/dl/123",title="Alpha")
        counts=dict(roleCount=2,lineCount=3)
        gb=dict(files=[dict(id="456",name="test.zip")])
        clipcounts._files.cache_clear()
        with patch.object(catalog,"cv_info",return_value=item),patch.object(catalog,"banana_info",return_value=gb), \
             patch.object(zipmetadata,"counts",return_value=[counts]) as reader,patch.object(catalog,"download") as full:
            keys=["gamebanana/123","choicervoicer/alpha"]
            for attempt in range(50):
                ready=self.request(None,"catalog/counts",keys=keys)
                if len(ready)==2:break
                sleep(.02)
            self.assertEqual(ready,{k:counts for k in keys})
            self.assertEqual(self.request(None,"catalog/counts",keys=keys),ready)
            self.assertEqual(self.request(None,"catalog/counts",keys=["gamebanana/123/456"]),{"gamebanana/123/456":counts})
            self.assertEqual(reader.call_count,2)
            for key in ["steam/123","gamebanana/abc","choicervoicer/alpha/beta","https://example.invalid"]:
                self.request(None,"catalog/counts",keys=[key],expected=400)
            archive_path=clipcounts.archive(item)
            archive_path.write_bytes(b"existing")
            self.assertEqual(catalog.cv_download("alpha",server.WORK),("Alpha",archive_path))
            full.assert_not_called()
        clipcounts._files.cache_clear()

    def test_browse_cutoff_and_local_exemption(self):
        limit=100_000_000
        self.assertEqual([catalog.browse_size(x) for x in [None,0,-1,limit-1,limit,limit+1]],
                         [False,False,False,True,False,False])
        self.assertEqual(catalog.size_label(limit-1),"99.9 MB")
        rows=[dict(consumer_appid=5099290,file_type=0,title="Clip",publishedfileid=i+1,file_size=n)
              for i,n in enumerate([limit-1,limit,limit+1,None,"bad"])]
        steam=dict(results=rows,total_count=45,total_pages=2)
        data=dict(renderContext=dict(queryData=dict(queries=[dict(state=dict(data=steam))])))
        html='<script id="valve-ssr-data">'+json.dumps(data)+'</script>'
        items,more=catalog.workshop_results(html,"5099290",1)
        self.assertEqual([x["sizeBytes"] for x in items],[limit-1])
        self.assertTrue(more)
        linked=dict(rows[1],publishedfileid="123",result=1,visibility=0,consumer_app_id=5099290)
        with patch.object(catalog,"fetch",return_value=json.dumps(dict(response=dict(publishedfiledetails=[linked])))):
            self.request(None,"catalog/info",source="steam",id="123",expected=400)
        row=dict(id="local",title="Long scene",durationMs=474000,characters=[],lines=[])
        with patch.object(duboff,"ROOT",server.WORK/"scenes"),patch.object(duboff,"listing",return_value={"local":row}):
            folder=duboff.cached("local")
            folder.mkdir(parents=True)
            with (folder/"clip.mp4").open("wb") as f:
                f.truncate(limit+1)
            result=self.request(None,"catalog/search",source="duboff",query="Long scene")
            self.assertEqual([r["id"] for r in result["items"]],["local"])
            self.assertTrue(self.request(None,"catalog/info",source="duboff",id="local")["cached"])

    def test_browse_gamebanana_versions(self):
        catalog._banana_profile.cache_clear()
        self.addCleanup(catalog._banana_profile.cache_clear)
        def profile(url):
            key=int(url.split("/")[-2])
            sizes=[100_000_000,120_000_000,None]
            if key==111:
                sizes.append(99_999_999)
            return json.dumps(dict(_idRow=key,_aGame=dict(_idRow=20674),_sName="Clip",_aFiles=[
                dict(_sFile=f"item{i}.zip",_idRow=i+1,_nFilesize=n) for i,n in enumerate(sizes)]))
        payload=dict(_aRecords=[dict(_idRow=k,_aGame=dict(_idRow=20674),_sName="Clip",
                                     _sModelName="Mod",_bHasFiles=True) for k in (111,222)])
        with patch.object(catalog,"fetch",side_effect=profile) as fetch:
            items=catalog.banana_results(payload)
            self.assertEqual([(x["id"],x["sizeBytes"]) for x in items],[("111",99_999_999)])
            info=self.request(None,"catalog/info",source="gamebanana",id="111")
            self.assertEqual([x["id"] for x in info["files"]],["4"])
            self.request(None,"catalog/info",source="gamebanana",id="222",expected=400)
            self.assertEqual(fetch.call_count,2)

    def test_browse_choicer_checks_headers_only(self):
        catalog.cv_size.cache_clear()
        self.addCleanup(catalog.cv_size.cache_clear)
        def item(slug):
            return dict(source="choicervoicer",id=slug,detail="0:20",packSize="98 MB",
                        download=catalog.CV_FILES+f"/mods/dub/{slug}/download/{slug}.zip")
        def head(request,timeout):
            self.assertEqual(request.get_method(),"HEAD")
            response=MagicMock()
            response.__enter__.return_value=response
            response.status=200
            n={"small":"99999999","big":"100000000","unknown":None}[request.full_url.split("/")[-3]]
            response.headers={"Content-Length":n}
            return response
        with patch.object(catalog,"build_opener") as op,patch.object(catalog,"cv_info",side_effect=item):
            op.return_value.open.side_effect=head
            result=catalog.sized_page([item(k) for k in ("big","small","unknown")])
            self.assertEqual([x["sizeBytes"] for x in result],[99_999_999])
            self.request(None,"catalog/info",source="choicervoicer",id="big",expected=400)
            self.assertEqual(op.return_value.open.call_count,3)

    def test_choicer_search_and_import(self):
        rows=[dict(slug=f"sample-{i}",title=f"Sample {i}",creator="A player",modType="dub-pack",
                   hostingStatus="self-hosted-authorized",thumbnail="https://example.invalid/a",
                   summaryValue="7 dub clips",fileSize="16 MB") for i in range(17)]
        rows.extend([dict(rows[0],slug="../unsafe"),dict(rows[0],slug="menu",modType="menu-pack"),
                     dict(rows[0],slug="unknown",hostingStatus="external")])
        rows[0]["thumbnail"]=catalog.CV_MEDIA+"/mods/dub/sample-0/web/cover.webp"
        rows[2]["thumbnail"]=catalog.CV_MEDIA+"/mods/dub/2/web/cover.webp"
        catalog.page_items.cache_clear()
        catalog.cv_index.cache_clear()
        self.addCleanup(catalog.page_items.cache_clear)
        self.addCleanup(catalog.cv_index.cache_clear)
        params=dict(source=catalog.CV,query="player SAMPLE")
        with patch.object(catalog,"cv_size",return_value=16_000_000),patch.object(catalog,"fetch",return_value=json.dumps(rows)) as fetch, \
             patch.object(catalog,"time") as clock:
            clock.time.return_value=1700000000
            result=self.request(None,"catalog/search",**params)
            self.assertEqual(result["nextSources"],[catalog.CV])
            self.assertEqual(len(result["items"]),15)
            self.assertEqual(result["items"][0]["preview"],rows[0]["thumbnail"])
            self.assertFalse(result["items"][1]["preview"])
            self.assertEqual(result["items"][2]["download"],catalog.CV_FILES+"/mods/dub/2/download/2.zip")
            result=self.request(None,"catalog/search",page=2,**params)
            self.assertEqual(len(result["items"]),2)
            self.assertFalse(result["more"])
            link=dict(source=catalog.CV,id="sample-0")
            info=self.request(None,"catalog/info",**link)
            url=catalog.CV_FILES+"/mods/dub/sample-0/download/sample-0.zip"
            self.assertEqual(info["download"],url)
            self.assertEqual(info["lineCount"],7)
            self.assertNotIn("roleCount",info)
            catalog.check_url(url)
            for bad in ("../unsafe","menu","unknown","absent","a/../sample-0","https://other.invalid"):
                self.request(None,"catalog/info",source=catalog.CV,id=bad,expected=400)
            for bad in (url+"?redirect=1",url.replace("sample-0.zip","another.zip"),
                        url.replace(".dev/",".dev.invalid/"),catalog.CV_SITE+"/other"):
                with self.assertRaises(catalog.ImportProblem):
                    catalog.check_url(bad)
            fetch.assert_called_once_with(catalog.CV_SITE+"/pack-index.json")
            wav=server.WORK/"line.wav"
            server.ffmpeg("-f","lavfi","-i","sine=duration=0.6",wav)
            clip=archive(("voice.wav",wav.read_bytes()),("voice.txt","A test"),("ignored.exe",b"MZ"))
            response=BytesIO(clip)
            response.headers={"Content-Length":str(len(clip))}
            with patch.object(catalog,"connect",return_value=response) as connect:
                self.request(self.a,"pack",rev=0,url="https://other.invalid",**link)
                connect.assert_called_once_with(url)
            state=self.request(self.a,"state")
            self.assertEqual(state["clip"]["name"],"Sample 0")
            updated=self.request(None,"catalog/search",**params)["items"][0]
            self.assertEqual((updated["roleCount"],updated["lineCount"]),(1,1))
            self.assertEqual(state["roles"][0]["lines"][0]["text"],"A test")
            self.assertTrue(any(state["peaks"]))

    def test_voicerpacks_rate_limit(self):
        from urllib.error import HTTPError
        cause=HTTPError(catalog.VP_SITE,429,"Slow down",{"Retry-After":"240"},None)
        error=catalog.ImportProblem("Unavailable")
        error.__cause__=cause
        action=MagicMock(side_effect=[error,"ready"])
        action.__name__="listing"
        with patch.object(vp_cache.time,"sleep") as pause:
            self.assertEqual(vp_cache.paced(action,"key"),"ready")
            self.assertEqual([c.args[0] for c in pause.call_args_list],[1.5,240,1.5])
        cause.headers={}
        self.assertGreater(vp_cache.retry_delay(cause,1),vp_cache.retry_delay(cause,0))
        with patch.object(vp_cache,"paced",return_value=(["scene"],False)) as paced, \
             patch.object(vp_cache,"cached",return_value={"id":"scene"}) as found:
            vp_cache.sync(resume=True)
            found.assert_called_once_with("scene",verify=True)
            paced.assert_called_once_with(catalog.vp_listing,"",1,0)

    def test_voicerpacks_local_cache(self):
        import hashlib
        for cache in (catalog.page_items,catalog.vp_listing,catalog.vp_profile):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        key="hosted-scene"
        version="Ab0_y-Z12345"
        url=catalog.VP_SITE+"/packs/"+key
        info=dict(id=key,source=catalog.VP,title="Cache test",url=url,revision=version,roleCount=3)
        link=dict(id=key,source=catalog.VP)
        video=server.WORK/"clip.mp4"
        server.ffmpeg("-f","lavfi","-i","testsrc2=size=320x180:duration=2:rate=12","-c:v","libx264",video)
        manifest=dict(video="clip.mp4",lines=[dict(start=.25,end=1,text="Hello",character="Alex")])
        body=archive(("clip.mp4",video.read_bytes()),("clip.json",json.dumps(manifest)),("unsafe.exe",b"MZ"))
        checksum=hashlib.sha256(body).hexdigest()
        def response(*args,**kw):
            stream=BytesIO(body)
            stream.headers={"Content-Length":str(len(body))}
            return stream
        with patch.object(catalog,"connect",side_effect=response) as connect:
            with self.assertRaises(catalog.ImportProblem):
                vp_cache.store(info,{"0"*16})
            self.assertFalse(list(vp_cache.ROOT.iterdir()))
            self.assertEqual(vp_cache.store(info,{checksum[:16]}),"saved")
            self.assertEqual(vp_cache.store(info,{checksum[:16]}),"cached")
            self.assertEqual(connect.call_count,2)
        path=vp_cache.ROOT/(version+".zip")
        self.assertTrue(path.is_file())
        self.assertFalse(path.stat().st_mode&0o111)
        self.assertIsNone(vp_cache.cached(key,"Zzzzzzzzzzzz"))
        with patch.object(catalog,"connect",side_effect=AssertionError("unexpected download")), \
             patch.object(catalog,"vp_listing",side_effect=catalog.ImportProblem("offline")):
            result=self.request(None,"catalog/search",source=catalog.VP,query="Cache")
            self.assertFalse(result["errors"])
            self.assertEqual(len(result["items"]),1)
            row=result["items"][0]
            self.assertEqual((row["roleCount"],row["lineCount"]),(1,1))
            self.assertNotIn("sha256",row)
            self.assertEqual(self.request(None,"catalog/info",**link),row)
            self.assertFalse(self.request(None,"catalog/search",source=catalog.VP,query="other")["items"])
            self.request(self.a,"pack",rev=0,**link)
            self.assertEqual(self.request(self.a,"state")["roles"][0]["name"],"Alex")
            self.assertEqual(path.read_bytes(),body)
        path.write_bytes(b"X"+body[1:])
        self.assertIsNone(vp_cache.cached(key,version,verify=True))
        with patch.object(catalog,"connect",side_effect=response) as connect:
            with server.scratch(server.WORK) as scratch:
                online=catalog.vp_download(info,scratch)
                self.assertEqual(online.read_bytes(),body)
                self.assertNotEqual(path,online)
            connect.assert_called_once_with(catalog.VP_SITE+"/api/download/"+version,referer=url)

    def test_voicerpacks_description_counts(self):
        def about(text):
            return '<section aria-labelledby="about-heading"><div>'+text+'</div></section>'
        related='<section aria-label="Related">31 roles and 120 lines</section>'
        self.assertEqual(catalog.vp_counts("",about("54 lines across 11 roles.")+related),
                         dict(lineCount=54,roleCount=11))
        self.assertEqual(catalog.vp_counts("22 timed lines.",about("22 lines split between the two roles.")),
                         dict(lineCount=22,roleCount=2))
        self.assertEqual(catalog.vp_counts("28 clips.",related),{})
        self.assertEqual(catalog.vp_counts("23 lines, 48 s.",about("3-5 roles.")),dict(lineCount=23))
        self.assertEqual(catalog.vp_counts("24 dubbed lines.",about("25 lines.")),{})
        self.assertEqual(catalog.vp_counts("Over 10 lines.",about("2 lines per character.")),{})
        self.assertEqual(catalog.vp_counts("",about("<b>24</b>&nbsp;dubbed lines.")),dict(lineCount=24))

    def test_voicerpacks_browse_and_import(self):
        for cache in (catalog.page_items,catalog.vp_listing,catalog.vp_profile):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        keys=["scene","external","large","unknown","voice","boundary","another"]
        def fixture(url):
            catalog.check_url(url)
            if "?" in url:
                self.assertIn("type=dub&origin=hosted&q=A+%26+B&page=1",url)
                return "".join(f'<a href="/packs/{slug}">scene</a>' for slug in keys)
            slug=url.split("/")[-1]
            size={"large":"191 MB","unknown":"?","boundary":"95.4 MB"}.get(slug,"18.5 MB")
            kind="Voice Packs" if slug=="voice" else "Dub Packs"
            props=dict(packSlug=slug,versionId="Ab0_y-Z12345",external="$undefined")
            if slug=="external":
                props["external"]={"url":"https://gamebanana.com/mods/123"}
            work={"@type":"CreativeWork","name":"Scene","url":url,"image":"https://other.invalid/x"}
            if slug=="another":
                work["description"]="54 lines across 11 roles."
            return (f'<span>{kind}</span><span><svg></svg>Validated upload</span><h1>Scene</h1>'
                    f'<script type="application/ld+json">{json.dumps([work])}</script>'
                    f'<aside aria-label="Download and stats"><dt>File size</dt><dd>{size}</dd>'
                    '<dt>Clips</dt><dd>29</dd></aside>'
                    +json.dumps(json.dumps(props,separators=(",",":"))))
        params=dict(source="voicerpacks",query="A & B")
        link=dict(source="voicerpacks",id="scene")
        with patch.object(catalog,"fetch",side_effect=fixture),patch.object(catalog,"connect") as connect:
            result=self.request(None,"catalog/search",**params)
            self.assertEqual(result["nextSources"],["voicerpacks"])
            self.assertEqual([item["id"] for item in result["items"]],["scene"])
            self.assertFalse(result["items"][0]["preview"])
            self.assertNotIn("lineCount",result["items"][0])
            second=self.request(None,"catalog/search",page=2,**params)
            self.assertFalse(second["more"])
            self.assertEqual(second["items"][0]["id"],"another")
            self.assertEqual(second["items"][0]["lineCount"],54)
            self.assertEqual(second["items"][0]["roleCount"],11)
            info=self.request(None,"catalog/info",source="voicerpacks",id="another")
            self.assertEqual((info["roleCount"],info["lineCount"]),(11,54))
            clipcounts.remember("voicerpacks","another",dict(roleCount=10,lineCount=52),"Ab0_y-Z12345")
            updated=self.request(None,"catalog/search",page=2,**params)["items"][0]
            self.assertEqual((updated["roleCount"],updated["lineCount"]),(10,52))
            for slug in keys[1:-1]+["../scene","scene?redirect","a/b"]:
                self.request(None,"catalog/info",source="voicerpacks",id=slug,expected=400)
            self.request(self.a,"pack",source="voicerpacks",id="external",rev=0,expected=400)
            connect.assert_not_called()
            response=BytesIO()
            response.headers={"Content-Length":str(catalog.BROWSE_LIMIT)}
            connect.return_value=response
            self.request(self.a,"pack",rev=0,expected=400,**link)
            video,audio=server.WORK/"clip.ogv",server.WORK/"voice.ogg"
            server.ffmpeg("-f","lavfi","-i","testsrc2=size=320x180:duration=2:rate=12","-c:v","libtheora",video)
            server.ffmpeg("-f","lavfi","-i","sine=duration=0.4","-c:a","libvorbis",audio)
            clip=archive(("dub_video.ogv",video.read_bytes()),("voice.ogg",audio.read_bytes()),
                         ("voice.ini",'[data]\ndub_timestamps=[0.25,1.0]\ndub_characters=["A","B"]'),
                         ("ignore.exe",b"MZ"))
            response=BytesIO(clip)
            response.headers={"Content-Length":str(len(clip))}
            connect.return_value=response
            self.request(self.a,"pack",rev=0,url="https://other.invalid",**link)
            url=catalog.VP_SITE+"/api/download/Ab0_y-Z12345"
            connect.assert_called_with(url,referer=catalog.VP_SITE+"/packs/scene")
            updated=self.request(None,"catalog/info",**link)
            self.assertEqual((updated["roleCount"],updated["lineCount"]),(2,2))
            self.assertTrue(any(self.request(self.a,"state")["peaks"]))
            catalog.check_url(url)
            for bad in [url+"/redirect",url+"?url=x",url.replace(".com/",".com.invalid/")]:
                with self.assertRaises(catalog.ImportProblem):
                    catalog.check_url(bad)
            with self.assertRaises(catalog.ImportProblem):
                catalog.SafeRedirects().redirect_request(catalog.Request(url),None,302,"",{},"https://gamebanana.com/")

    def test_choicer_download_size_checks(self):
        for declared,body in [(catalog.MAX_PACK+1,b""),(10,b"short"),(None,b"")]:
            response=BytesIO(body)
            response.headers={} if declared is None else {"Content-Length":str(declared)}
            with server.scratch(server.WORK) as folder,patch.object(catalog,"connect",return_value=response):
                with self.assertRaises(catalog.ImportProblem):
                    catalog.download("unused",None,folder)

    def test_choicer_voice_metadata_and_compilation(self):
        root="packs_voice/Show/"
        data=archive(("packs_player/Greet.wav",b"RIFF1234WAVE"),(root+"Line.wav",b"RIFF1234WAVE"),
                     (root+"Line.txt",'[data]\ncaption="Hello!"\nimage="CloseUp.png"\ndub_characters=["Voice One"'),
                     (root+"closeup.png",b"\x89PNG\r\n\x1a\n"),("packs_voice/Scene/dub_video.ogv",b"OggS"),
                     ("packs_voice/Scene/Other.ogg",b"OggS"),(root+"_backing_track.wav",b"RIFF1234WAVE"))
        path=server.WORK/"fixture.zip"
        path.write_bytes(data)
        entries=server.packs.scan(path,server.WORK/"checked")
        choice=(root+"Line.wav").casefold()
        self.assertEqual([k for k,_ in server.packs.choices(entries)],["packs_voice/scene/dub_video.ogv",choice])
        self.assertEqual(server.packs.companion(entries,choice),entries[root.casefold()+"closeup.png"][1])
        lines,_=server.packs.script(entries,choice,2)
        self.assertEqual(lines,[(0,2,"Voice One","Hello!")])

    def test_scene_filters_paging_and_api(self):
        row=dict(id="example",title="Test",characters=[dict(id="a",name="Guest")],durationMs=1000,
                 lines=[dict(characterId="a",startMs=11,endMs=500,text="Test")])
        pages=[[row,dict(row,id="cv",sourcePack={"site":"Choicer Voicer"})],
               dict(scenes=[dict(row,id="external",sourcePack=dict(site="Dub-Off Editor",
                     url="https://gamebanana.com/mods/100"))],next="second"),
               dict(scenes=[dict(row,id="other",community=True),dict(row,id="cv-url",
                     sourceUrl="https://choicervoicer.com/packs/test/")])]
        with patch.object(duboff,"ROOT",server.WORK/"scenes"),patch.object(duboff,"read_json",side_effect=pages) as fetch, \
             patch.object(duboff.time,"sleep"):
            rows=duboff.refresh()
            self.assertEqual(list(rows),["example","other"])
            self.assertEqual(fetch.call_args.args[0],"/api/community/scenes?cursor=second")
            params=dict(source="duboff",query="guest")
            results=self.request(None,"catalog/search",**params)
            self.assertEqual([r["id"] for r in results["items"]],["example","other"])
            self.assertEqual(self.request(None,"catalog/scene-status")["total"],2)
            self.assertEqual(self.request(None,"catalog/info",source="duboff",id="example")["lines"],row["lines"])
            for key in ("../example","cv","external","cv-url","https://other.invalid/file"):
                self.request(None,"catalog/info",source="duboff",id=key,expected=400)
                self.request(self.a,"pack",source="duboff",id=key,rev=0,expected=400)
            self.assertEqual(fetch.call_count,3)

    def test_scene_download_and_reuse(self):
        root=server.WORK/"scenes"
        row=dict(id="scene-1",title="Voices",durationMs=1000,hasBackground=True,
                 hasVocals=False,characters=[dict(id="a",name="Guest",hasPortrait=True),
                 dict(id="b",name="Guest")],lines=[dict(characterId="a",startMs=0,endMs=67,text="A"),
                 dict(characterId="b",startMs=300,endMs=900,text="B")])
        video=server.WORK/"clip.mp4"
        audio=server.WORK/"reference.m4a"
        background=server.WORK/"background.m4a"
        photo=server.WORK/"photo.jpg"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=1:rate=12","-c:v","libx264",video)
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",audio)
        server.ffmpeg("-f","lavfi","-i","anullsrc=d=1",background)
        server.ffmpeg("-f","lavfi","-i","color=size=100x100","-frames:v",1,"-threads",1,photo)
        files={"clip-720.mp4":video,"original.m4a":audio,"background.m4a":background,"char-a.jpg":photo}
        def asset(path):
            self.assertTrue(path.startswith("/scenes/scene-1/"))
            buf=BytesIO(files[Path(path).name].read_bytes())
            buf.headers={}
            return buf
        root.mkdir()
        duboff.atomic_json(root/"index.json",{row["id"]:row})
        with patch.object(duboff,"ROOT",root),patch.object(duboff,"get",side_effect=asset) as get:
            option=self.request(self.b,"suggest",source="duboff",id="scene-1",rev=0)["options"][0]["option"]
            self.request(self.a,"vote",option=option,rev=0)
            get.assert_not_called()
            self.request(self.b,"vote",option=option,rev=0)
            state=self.wait_for_winner()
            self.assertFalse(state["selecting"])
            self.assertTrue(any(state["peaks"]))
            self.assertTrue(state["clip"]["backing"])
            self.assertTrue(state["roles"][0]["portrait"])
            self.assertEqual([r["name"] for r in state["roles"]],["Guest","Guest 2"])
            self.assertEqual(state["roles"][0]["lines"][0]["end"],.067)
            self.assertEqual(duboff.download("scene-1")[1],root/"packs"/"scene-1")
            self.assertEqual(get.call_count,len(files))
            self.assertEqual(self.request(None,"catalog/scene-status")["cached"],1)

    def test_scene_storage_limit_and_bad_media(self):
        row=dict(id="bounded",title="Clip",durationMs=1000)
        with patch.object(duboff,"ROOT",server.WORK/"scenes"),patch.object(duboff,"get") as get:
            with patch.object(duboff,"LIMIT",1),self.assertRaises(catalog.ImportProblem):
                duboff.ensure(row)
            get.assert_not_called()
            bad=BytesIO(b"MZ-no-video")
            bad.headers={}
            get.return_value=bad
            with self.assertRaises(catalog.ImportProblem):
                duboff.ensure(row)
            self.assertFalse(duboff.cached(row["id"]).exists())
            self.assertFalse(list(duboff.ROOT.rglob("*.partial")))

    def test_count_controls_local_index(self):
        with patch.object(duboff,"ROOT",server.WORK/"scenes"), \
             patch.object(catalog,"connect",side_effect=AssertionError("remote request")), \
             patch.object(duboff,"refresh",side_effect=AssertionError("scene download")):
            duboff.ROOT.mkdir()
            rows={str(i):dict(id=str(i),title="Cast "+str(i),characters=[],durationMs=1000,
                              lines=[dict(characterId=str(j%3)) for j in range(i+1)]) for i in range(38)}
            duboff.atomic_json(duboff.ROOT/"index.json",rows)
            vp_cache.ROOT.mkdir()
            (vp_cache.ROOT/"Ab0_y-Z12345.zip").write_bytes(b"cached")
            pack=dict(id="outside",title="Cast outside",source=catalog.VP,roleCount=4,lineCount=88,
                      revision="Ab0_y-Z12345",sizeBytes=6,sha256="not public")
            (vp_cache.ROOT/"outside.json").write_text(json.dumps(pack))
            def local(source,query=""):
                return self.request(None,"catalog/search",source=source,query=query,localOnly=True)["items"]
            self.assertEqual(len(local("all","cast")),39)
            self.assertEqual(max(r["lineCount"] for r in local("duboff")),38)
            self.assertEqual(local("gamebanana"),[])
            self.assertEqual(local("voicerpacks","Missing"),[])
            last,=local("all","outside")
            self.assertEqual((last["roleCount"],last["lineCount"]),(4,88))
            self.assertNotIn("sha256",last)
        combined=clipcounts.combined([dict(roleCount=1,lineCount=20),dict(roleCount=3,lineCount=5)])
        self.assertEqual(combined["countPairs"],[[1,20],[3,5]])

    def test_pagination_tracks_sources_before_filtering(self):
        def fixture(url):
            if url==catalog.CV_SITE+"/pack-index.json":
                return json.dumps([dict(slug="other",title="unrelated",modType="voice-pack",
                                        hostingStatus="self-hosted-authorized")])
            if "gamebanana.com" in url:
                return json.dumps(dict(_aMetadata=dict(_nRecordCount=31,_nPerpage=15),
                                       _aRecords=[dict(_bHasFiles=False)]))
            app="5099290" if "5099290" in url else "5259730"
            data=dict(results=[dict(banned=True,consumer_appid=app,file_type=0)],
                      total_count=31,total_pages=2 if app=="5099290" else 1)
            payload=dict(renderContext=dict(queryData=dict(queries=[dict(state=dict(data=data))])))
            return '<script id="valve-ssr-data">'+json.dumps(payload)+'</script>'
        catalog.page_items.cache_clear()
        self.addCleanup(catalog.page_items.cache_clear)
        catalog.cv_index.cache_clear()
        self.addCleanup(catalog.cv_index.cache_clear)
        with patch.object(duboff,"listing",return_value={}),patch.object(catalog,"vp_page",return_value=([],False)), \
             patch.object(catalog,"fetch",side_effect=fixture) as fetch, \
             patch.object(catalog.time,"time",return_value=2000):
            query=dict(source="all",query="filtered")
            result=catalog.search(query)
            self.assertEqual(result["items"],[])
            self.assertTrue(result["more"])
            self.assertEqual(result["nextSources"],["gamebanana","5099290"])
            self.assertEqual(catalog.search(query),result)
            self.assertEqual(fetch.call_count,3)
            result=catalog.search(dict(query,page=2,remaining=result["nextSources"]))
            self.assertEqual(result["nextSources"],["gamebanana"])
            self.assertEqual(fetch.call_count,5)
            result=catalog.search(dict(query,page=3,remaining=result["nextSources"]))
            self.assertFalse(result["more"])
            self.assertEqual(fetch.call_count,6)
            with self.assertRaises(catalog.ImportProblem):
                catalog.search(dict(query,source="workshops",remaining=["gamebanana"]))

    @unittest.skipUnless(catalog.os.environ.get("DUB_IMAGE_TESTS")=="1","Docker image smoke test")
    def test_clip_feed_and_cache(self):
        subprocess.run(["deno","eval",r"""
        import {ClipFeed,selectClips,cachedPages,choicerLink,voicerPacksLink,duboffLink,countLabel,sourceUrl} from './public/clips.js'
        const assert=(ok)=>{if(!ok)throw Error('Clip feed assertion failed')}
        assert(sourceUrl("gamebanana","37")==="https://gamebanana.com/mods/37")
        assert(sourceUrl("5099290","37").endsWith("?id=37"))
        assert(sourceUrl("duboff","clip-1")==="https://app.dub-off.com/solo/clip-1")
        assert(sourceUrl("choicervoicer","clip-1")==="https://choicervoicer.com/packs/clip-1/")
        assert(sourceUrl("voicerpacks","clip-1")==="https://voicerpacks.com/packs/clip-1")
        assert(!sourceUrl("unknown","37")&&!sourceUrl("gamebanana","37 extra"))
        assert(!sourceUrl("voicerpacks","example.invalid/clip"))
        assert(countLabel({roleCount:1},"role")==="1 role")
        assert(countLabel({lineCount:7},"line")==="7 lines")
        assert(countLabel({},"role")==="Roles &mdash;")
        assert(countLabel({roleCount:1,roleCountMax:3},"role")==="1&ndash;3 roles")
        assert(duboffLink(new URL("https://app.dub-off.com/solo/scene-id/cast"))==="scene-id")
        assert(!duboffLink(new URL("https://app.dub-off.com/solo/scenes")))
        assert(!duboffLink(new URL("https://app.dub-off.com.invalid/solo/scene-id")))
        const slug='sheldon-lee-cooper-you-dog-ai-ver-702995' 
        assert(choicerLink(new URL('https://choicervoicer.com/packs/'+slug+'/?a=1'))===slug)
        assert(!choicerLink(new URL('https://choicervoicer.com.invalid/packs/'+slug)))
        assert(!choicerLink(new URL('https://choicervoicer.com/packs/a/b')))
        assert(voicerPacksLink(new URL('https://voicerpacks.com/packs/the-muffin-man/?q=x'))==='the-muffin-man')
        assert(!voicerPacksLink(new URL('https://voicerpacks.com.invalid/packs/a')))
        assert(!voicerPacksLink(new URL('https://voicerpacks.com/api/download/Ab0_y-Z12345')))
        const a={source:'5099290',id:'1'}, b={source:'gamebanana',id:'1'}
        const first={items:[a,a,b],errors:{},nextSources:['5099290']}
        let now=0,calls=0
        const cache=cachedPages(async()=>{calls++;return first},()=>now)
        const params={query:'test',page:1,source:'all'}
        await Promise.all([cache(params),cache(params)])
        assert(calls===1)
        now=119999
        await cache(params)
        assert(calls===1)
        now=120000
        await cache(params)
        assert(calls===2)
        for(let page=2;page<=33;page++)await cache({...params,page})
        await cache(params)
        assert(calls===35)
        const feed=new ClipFeed('all','test')
        const pending=feed.next(cache)
        assert(feed.busy)
        assert(await feed.next(cache)===undefined)
        assert((await pending).length===2 && feed.page===2)
        assert(feed.remaining.join()==='5099290')
        let tries=0
        const retry=cachedPages(async args=>{
          assert(args.page===2&&args.query==='test'&&args.remaining.join()==='5099290')
          if(++tries===1)throw Error('offline')
          if(tries===2)return {items:[],errors:{'5099290':'error'},nextSources:[]}
          return {items:[a,{...a,id:'2'}],errors:{},nextSources:[]}
        })
        await feed.next(retry)
        assert(feed.error==='offline'&&feed.page===2)
        await feed.next(retry)
        assert(feed.error==='error'&&feed.page===2)
        assert((await feed.next(retry)).length===1)
        assert(!feed.more&&feed.seen.size===3&&!feed.error)
        await feed.next(retry)
        assert(tries===3)
        const rows=[
          {id:'x',source:'gamebanana'},
          {id:'a',source:'duboff',roleCount:2,lineCount:10},
          {id:'b',source:'duboff',roleCount:12,lineCount:3},
          {id:'c',source:'voicerpacks',roleCount:2,lineCount:30},
          {id:'d',source:'5099290',roleCount:4}
        ]
        const ids=(options,data=rows)=>selectClips(data,options).map(item=>item.id).join('')
        assert(ids({sort:'roleAsc'})==='acdbx')
        assert(ids({sort:'roleDesc'})==='bdacx')
        assert(ids({sort:'lineAsc'})==='bacxd')
        assert(ids({sort:'lineDesc'})==='cabxd')
        assert(ids({roleMin:2,roleMax:2})==='ac')
        assert(ids({roleMax:4,lineMin:10,lineMax:30,sort:'lineDesc'})==='ca')
        assert(ids({roleMin:3,lineMin:10})==='')
        assert(ids({})==='xabcd')
        const pack={id:'p',roleCount:1,roleCountMax:3,lineCount:5,lineCountMax:20,countPairs:[[1,20],[3,5]]}
        assert(ids({roleMin:2,lineMin:10},[pack])==='')
        assert(ids({roleMax:1,lineMin:15},[pack])==='p')
        assert(ids({sort:'roleDesc'},[rows[1],pack])==='pa')
        const more=new ClipFeed('all','')
        await more.next(async()=>({items:rows.slice(0,2),nextSources:['duboff'],errors:{}}))
        more.includeLocal(rows.slice(1,4))
        assert(ids({sort:'lineDesc'},more.items(true))==='cabx')
        await more.next(async()=>({items:rows.slice(2),nextSources:[],errors:{}}))
        assert(ids({},more.items(true))==='xabcd')
        Object.assign(more.seen.get('gamebanana/x'),{roleCount:3,lineCount:50})
        assert(ids({lineMin:11,sort:'lineDesc'},more.items(true))==='xc')
        assert(rows[0].lineCount===undefined)
        """],check=True,timeout=10)

    def test_steamcmd_missing_key_in_log(self):
        log=server.WORK/"workshop_log.txt"
        log.write_text("[AppID 5099290] Download item 123 requested by app\n[AppID 5099290] Missing decryption key\n")
        with patch.object(catalog.Path,"home",return_value=server.WORK), \
             patch.object(subprocess,"Popen") as launch:
            target=server.WORK/"Steam/logs/workshop_log.txt"
            target.parent.mkdir(parents=True)
            log.replace(target)
            job=launch.return_value.__enter__.return_value
            job.returncode=1
            def finish(timeout):
                with target.open("a") as stream:
                    stream.write("[AppID 5099290] Download item 123 requested by app\n"
                                 "[AppID 5099290] Update canceled (Missing decryption key)\n")
                return b"ERROR! Download item 123 failed (Failure).",None
            job.communicate.return_value=(b"Failure",None)
            with server.scratch(server.WORK) as folder,self.assertRaises(catalog.ImportProblem) as error:
                catalog.fetch_workshop("/test/steamcmd.sh","5099290","123",folder)
            self.assertEqual(error.exception.status,502)
            job.communicate.side_effect=finish
            with server.scratch(server.WORK) as folder,self.assertRaises(catalog.ImportProblem) as error:
                catalog.fetch_workshop("/test/steamcmd.sh","5099290","123",folder)
            self.assertEqual(error.exception.status,403)
            self.assertIn("decryption key",str(error.exception))

    def test_steamcmd_denied_or_incomplete(self):
        with patch.object(subprocess,"Popen") as launch:
            for app,key in (("1","42"),("5259730","123 +quit")):
                with self.assertRaises(catalog.ImportProblem):
                    catalog.fetch_workshop("/test/steamcmd.sh",app,key,server.WORK)
            launch.assert_not_called()
            job=launch.return_value.__enter__.return_value
            job.returncode=0
            for msg,status in ((b"ERROR! Download item 123 failed (Access Denied).",403),
                               (b"Success. Downloaded item 123",502)):
                job.communicate.return_value=(msg,None)
                with server.scratch(server.WORK) as folder,self.assertRaises(catalog.ImportProblem) as caught:
                    catalog.fetch_workshop("/test/steamcmd.sh","5259730","123",folder)
                self.assertEqual(caught.exception.status,status)

    def test_public_workshop_download(self):
        audio=server.WORK/"tone.wav"
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",audio)
        data=archive(("test.wav",audio.read_bytes()))
        row=dict(publishedfileid="321",result=1,visibility=0,consumer_app_id=5099290,
                 file_url="https://steamusercontent.com/ugc/123/456",file_size=len(data),title="Sound")
        def metadata(*args):
            return json.dumps(dict(response=dict(publishedfiledetails=[row])))
        with patch.object(catalog,"fetch",metadata), patch.object(catalog,"steam_folder",return_value=None):
            with patch.object(catalog,"connect",return_value=BytesIO(data)):
                self.request(self.a,"pack",source="5099290",id="321",rev=0)
                self.assertEqual(self.request(self.a,"state")["clip"]["name"],"Sound")
            row["file_url"]="https://example.org/ugc/123/456"
            with patch.object(catalog,"connect") as network:
                self.request(self.a,"pack",source="5099290",id="321",rev=1,expected=400)
                network.assert_not_called()

    def test_full_video_and_history(self):
        a,b=self.a,self.b
        password="testing-only-secret"
        for name,player in (("testAlice",a),("testBob",b)):
            self.request(None,"account/register",username=name,password=password)
            player["cookie"]=self.cookie
            self.request(player,"attach")
        self.request(None,"account/login",username="testAlice",password="wrong-password",expected=401)
        self.request(None,"account/register",username="testalice",password=password,expected=409)
        self.request(None,"account/library",expected=401)
        video=server.WORK/"long.mp4"
        server.ffmpeg("-f","lavfi","-i","color=size=800x450:duration=190:rate=2","-c:v","libx264",video)
        state=self.prepare_round(video,[("Narrator",185,186,"Final line")],height=360)
        role=state["roles"][0]["id"]
        self.request(a,"claim",rev=1,role=role)
        self.assertEqual(state["clip"]["duration"],190)
        self.request(a,"record",rev=1)
        take=server.WORK/"take.wav"
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",take)
        self.request(a,"take",take.read_bytes(),offset=0,role=role,line=state["roles"][0]["lines"][0]["id"],rev=1)
        for _ in range(200):
            if self.request(a,"state")["phase"]=="ready":
                break
            sleep(.05)
        self.request(a,"leave")
        self.request(b,"leave")
        first=self.request(None,"account/library",cookie=a["cookie"])["items"]
        second=self.request(None,"account/library",cookie=b["cookie"])["items"]
        self.assertEqual([i["kind"] for i in first],["video","take"])
        movie,voice=first
        self.assertEqual(movie["round_id"],voice["round_id"])
        self.assertEqual(movie["credits"],[{"name":"A","role":"Narrator"}])
        self.assertEqual(second,[movie])
        self.assertEqual(self.media(voice["id"],a["cookie"],206)[:4],b"RIFF")
        self.media(voice["id"],b["cookie"],404)
        self.media(movie["id"],"",404)
        self.request(None,"account/remove",item=voice["id"],cookie=b["cookie"],expected=404)
        self.request(None,"account/logout",cookie=a["cookie"])
        self.request(None,"account/library",cookie=a["cookie"],expected=401)
        accounts.initialize()
        self.request(None,"account/login",username="testAlice",password=password)
        a["cookie"]=self.cookie
        self.assertEqual(self.request(None,"account/library",cookie=a["cookie"])["items"],first)
        info=json.loads(subprocess.check_output(["ffprobe","-v","error","-show_entries",
            "stream=height,duration","-of","json",accounts.ROOT/movie["id"]]))
        self.assertEqual(info["streams"][0]["height"],360)
        self.assertAlmostEqual(float(info["streams"][0]["duration"]),190)
        self.assertAlmostEqual(float(info["streams"][1]["duration"]),190,delta=.1)
        self.request(None,"account/remove",cookie=a["cookie"],item=movie["id"])
        self.media(movie["id"],a["cookie"],404)
        self.media(movie["id"],b["cookie"],206)
        self.request(None,"account/remove",cookie=b["cookie"],item=movie["id"])
        self.assertFalse((accounts.ROOT/movie["id"]).exists())

    def test_editor_is_a_standalone_page(self):
        home=self.raw("GET","/")[2].decode()
        self.assertIn('href="/editor"',home.split('<main id="game"')[0])
        self.assertNotIn("editor",home.split('<main id="game"')[1])
        self.assertNotIn("editor",self.raw("GET","/app.js")[2].decode().lower())
        for url in ("/editor","/editor/","/editor.html"):
            status,headers,body=self.raw("GET",url)
            self.assertEqual(status,200)
            self.assertIn(b'src="/editor.js"',body)
            self.assertIn(b'id="editorPage"',body)
            self.assertNotIn(b'$name',body)
            self.assertNotIn(b'game"',body)
            self.assertNotIn(b'/app.js',body)
        self.assertFalse(server.DRAFTS)

    def test_editor_import_progress_reconnect_and_failure(self):
        state=self.request(None,"editor/open")
        cookie=self.cookie
        started,release=threading.Event(),threading.Event()
        def download(video,folder,height,report):
            server.speech.download_status("DL avc1 2500000 10000000",report)
            started.set()
            release.wait(5)
            raise RuntimeError("private tool details")
        with patch.object(server.speech,"download",side_effect=download):
            try:
                state=self.request(None,"editor/youtube",cookie=cookie,video="abcdefghijk",
                                   rev=state["rev"],scriptVersion=state["scriptVersion"])
                self.assertEqual(state["busy"],"download")
                self.assertTrue(started.wait(3))
                update=self.request(None,"editor/state",cookie=cookie,
                                    rev=state["rev"],scriptVersion=state["scriptVersion"])
                self.assertNotIn("roles",update)
                self.assertEqual(update["progress"]["steps"],
                                 [dict(label="Downloading video",percent=25,detail="2.5 MB")])
                self.assertGreaterEqual(update["progress"]["elapsed"],0)
                self.assertEqual(self.request(None,"editor/open",cookie=cookie)["progress"]["steps"],
                                 update["progress"]["steps"])
                self.assertIsNone(self.request(None,"editor/open")["progress"])
            finally:
                release.set()
            for _ in range(60):
                state=self.request(None,"editor/state",cookie=cookie)
                if not state["busy"]:
                    break
                sleep(.05)
            self.assertFalse(state["busy"])
            self.assertIsNone(state["progress"])
            self.assertTrue(state["analysisError"])
            self.assertNotIn("private",state["analysisError"])

    def test_editor_progress_steps(self):
        draft=server.ClipWorkspace()
        draft.start_job("download","Checking YouTube video")
        def steps():
            return draft.snapshot()["progress"]["steps"]
        server.speech.download_status("DL none 1200000 NA",draft.report)
        self.assertEqual(steps(),[dict(label="Downloading audio",detail="1.2 MB",percent=None)])
        server.speech.download_status("MERGE Merger",draft.report)
        self.assertEqual(steps()[0]["label"],"Combining video and audio")
        update=server.speech.media_progress(draft.report,"Converting video",10)
        update("out_time_us=N/A")
        self.assertIsNone(steps()[0]["percent"])
        update("out_time_us=5000000")
        self.assertEqual(steps()[0]["percent"],50)
        draft.finish_job()
        draft.start_job("analysis","Waiting for dialogue detection")
        draft.report("Identifying speakers",53.2,lane="voices")
        draft.report("Transcribing dialogue",lane="text")
        self.assertEqual([s["percent"] for s in steps()],[53,None])
        draft.report("Transcribing dialogue",85,lane="text")
        self.assertEqual([s["percent"] for s in steps()],[53,85])
        draft.report("Matching lines to speakers")
        self.assertEqual(len(steps()),1)
        draft.finish_job()
        self.assertIsNone(draft.snapshot()["progress"])

    def test_private_editor_pack_round_trip(self):
        lobby=self.request(self.a,"state")
        other=self.request(None,"editor/open")
        stranger=self.cookie
        self.assertTrue(stranger)
        self.assertIsNone(other["clip"])
        self.request(None,"editor/state",expected=410)
        cookie=self.a["cookie"]
        state=self.request(None,"editor/open",cookie=cookie)
        self.assertFalse({"code","host","players","phase"} & state.keys())
        self.assertEqual(len(server.ROOMS),1)
        def edit(op,blob=None,expected=200,**data):
            return self.request(None,"editor/"+op,blob,expected,cookie,
                                rev=state["rev"],scriptVersion=state["scriptVersion"],**data)
        edit("join",expected=404)
        video=server.WORK/"source.mp4"
        server.ffmpeg("-f","lavfi","-i","testsrc2=size=320x180:duration=2:rate=12","-c:v","libx264",video)
        edit("upload",video.read_bytes(),name="Test")
        state=edit("state")
        path="/media/"+state["clip"]["file"]
        self.assertEqual(self.raw("GET",path,{"Cookie":stranger})[0],404)
        self.assertEqual(self.raw("GET",path,{"Cookie":cookie})[0],200)
        self.assertIsNone(self.request(None,"editor/state",cookie=stranger)["clip"])
        old=state
        state=edit("add",name="Ann")
        self.request(None,"editor/clear",cookie=cookie,rev=old["rev"],scriptVersion=old["scriptVersion"],expected=409)
        edit("export",expected=400)
        state=edit("line",role=state["roles"][0]["id"],start=.25,end=1.75,text="Test cue")
        url="/media/"+edit("export")["file"]
        self.assertEqual(self.raw("GET",url,{"Cookie":stranger})[0],404)
        status,_,pack=self.raw("GET",url,{"Cookie":cookie})
        self.assertEqual(status,200)
        self.assertEqual(self.request(self.a,"state")["roles"],lobby["roles"])
        self.assertEqual(len(server.ROOMS),1)
        self.assertEqual(edit("open")["roles"],state["roles"])
        state=edit("clear")
        self.assertIsNone(state["clip"])
        self.assertEqual(self.raw("GET",url,{"Cookie":cookie})[0],404)
        self.request(self.a,"pack",pack,name="Prepared",rev=lobby["rev"])
        role,=self.request(self.a,"state")["roles"]
        self.assertEqual(role["name"],"Ann")
        cue,=role["lines"]
        self.assertEqual((cue["start"],cue["end"],cue["text"]),(.25,1.75,"Test cue"))

    def prepare_round(self,video,lines,**settings):
        state=self.request(None,"editor/open")
        cookie=self.cookie
        def edit(op,blob=None,**data):
            return self.request(None,"editor/"+op,blob,cookie=cookie,rev=state["rev"],
                                scriptVersion=state["scriptVersion"],**data)
        edit("upload",video.read_bytes(),name=video.name,**settings)
        state=edit("state")
        roles={}
        for name,start,end,text in lines:
            if name not in roles:
                state=edit("add",name=name)
                roles[name]=state["roles"][-1]["id"]
            state=edit("line",role=roles[name],start=start,end=end,text=text)
        url="/media/"+edit("export")["file"]
        status,_,pack=self.raw("GET",url,{"Cookie":cookie})
        self.assertEqual(status,200)
        self.request(self.a,"pack",pack,name=video.name,rev=0)
        return self.choose_current(1)

    def test_lobby_rejects_editor_requests(self):
        self.load_example()
        before=self.request(self.a,"state")
        role=before["roles"][0]
        cue=role["lines"][0]
        self.choose_current(0)
        self.request(self.b,"claim",role=role["id"],rev=before["rev"])
        edit=dict(role=role["id"],line=cue["id"],rev=before["rev"],
                  start=1,end=2,text="Updated dialogue")
        for op in ("youtube","analyze","line","unline","rename","delete","add"):
            self.request(self.b,op,expected=403,**edit)
            self.request(self.a,op,expected=404,**edit)
        self.request(self.a,"upload",b"raw",expected=404,rev=before["rev"])
        updated=self.request(self.b,"state")
        self.assertEqual(updated["phase"],"lobby")
        self.assertEqual(updated["roles"][0]["owner"],self.b["me"])
        cues=updated["roles"][0]["lines"]
        self.assertEqual(cues,role["lines"])

    def choose_current(self,rev):
        state=self.request(self.a,"vote",option="current",rev=rev)
        self.assertTrue(state["selecting"])
        state=self.request(self.b,"vote",option="current",rev=rev)
        self.assertFalse(state["selecting"])
        return state

    def wait_for_winner(self):
        for _ in range(160):
            state=self.request(self.a,"state")
            if not state["busy"]:
                return state
            sleep(.05)
        self.fail("Winner import timed out")

    def test_lobby_vote_permissions_and_tie(self):
        self.load_example()
        a,b=self.a,self.b
        def add(p,key):
            with patch.object(duboff,"info",return_value=dict(title="Choice "+key,roleCount=2,lineCount=3)):
                return self.request(p,"suggest",source="duboff",id=key,rev=0,title="Spoof")["options"]
        state=self.request(a,"state")
        self.assertTrue(state["selecting"])
        self.request(a,"claim",role=state["roles"][0]["id"],rev=0,expected=400)
        self.request(a,"record",rev=0,expected=400)
        self.request(b,"suggest",source="duboff",id="../bad",rev=0,expected=400)
        first=add(b,"one")[0]
        self.assertEqual(first["title"],"Choice one")
        self.assertEqual(first["by"],b["me"])
        self.assertEqual(len(add(a,"one")),2)
        second=add(a,"two")[1]
        self.request(b,"withdraw",rev=0,option=second["option"],expected=403)
        self.request(a,"vote",rev=0,option="bogus",expected=400)
        self.request(b,"vote",rev=0,option=second["option"])
        self.request(a,"break-tie",rev=0,option=second["option"],expected=400)
        state=self.request(b,"vote",rev=0,option=first["option"])
        self.assertEqual(state["votes"],{b["me"]:first["option"]})
        state=self.request(a,"vote",rev=0,option="current")
        self.assertCountEqual(state["tied"],["current",first["option"]])
        self.request(b,"break-tie",rev=0,option="current",expected=403)
        self.request(a,"break-tie",rev=0,option=second["option"],expected=400)
        self.request(b,"vote",rev=0,option="current",expected=400)
        state=self.request(a,"break-tie",rev=0,option="current")
        self.assertFalse(state["selecting"])
        self.request(a,"pack",name="Other",blob=b"bad",rev=0,expected=400)
        self.request(a,"vote",rev=0,option=first["option"],expected=400)
        self.request(a,"claim",rev=0,role=state["roles"][0]["id"])
        state=self.request(a,"revote",rev=0)
        self.assertFalse(state["votes"])
        self.assertIsNone(state["roles"][0]["owner"])
        self.assertEqual(len(state["options"]),3)
        self.request(a,"vote",rev=1,option=first["option"])
        state=self.request(b,"withdraw",rev=1,option=first["option"])
        self.assertFalse(state["votes"])

    def test_multiclip_vote_and_host_selection(self):
        a,b=self.a,self.b
        key="12345"
        folder=server.WORK/"steamapps/workshop/content/5099290"/key
        folder.mkdir(parents=True)
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",folder/"first.wav")
        (folder/"second.wav").write_bytes((folder/"first.wav").read_bytes())
        with patch.object(catalog,"steam_info",return_value=(dict(title="Clips",source="5099290"),"",256,"")), \
             patch.dict(catalog.os.environ,DUB_STEAM_LIBRARIES=str(server.WORK)):
            item=self.request(b,"suggest",source="5099290",id=key,rev=0)["options"][0]
            self.request(b,"vote",rev=0,option=item["option"])
            self.request(a,"vote",rev=0,option=item["option"])
            state=self.wait_for_winner()
            menu=state["choiceStage"]
            self.assertEqual(len(menu["choices"]),2)
            params=dict(rev=0,stage=menu["stage"],choice=1,winner=item["option"])
            self.request(b,"pack",expected=400,**params)
            self.request(a,"pack",**params)
            state=self.request(b,"state")
            self.assertFalse(state["selecting"])
            self.assertEqual(state["clip"]["name"],Path(menu["choices"][1]).stem)

    def test_votes_on_leave_and_join(self):
        self.load_example()
        a,b=self.a,self.b
        self.request(b,"vote",rev=0,option="current")
        c=self.request(a,"join",name="C")
        self.request(c,"vote",rev=0,option="current")
        self.request(b,"leave")
        state=self.request(a,"state")
        self.assertEqual(state["votes"],{c["me"]:"current"})
        self.request(a,"leave")
        state=self.request(c,"state")
        self.assertEqual(state["host"],c["me"])
        self.assertFalse(state["selecting"])

    def test_failed_winner_recovery_and_file_selection(self):
        self.load_example()
        a,b=self.a,self.b
        version=dict(source="gamebanana",id="123",file="4",rev=0)
        with patch.object(catalog,"banana_info",return_value=dict(title="File",files=[dict(id="4",name="Sample.zip")])):
            self.request(b,"suggest",expected=400,**dict(version,file="9"))
            item=self.request(b,"suggest",**version)["options"][0]
        self.assertEqual(item["variant"],"Sample.zip")
        with patch.object(catalog,"banana_download",side_effect=OSError) as download:
            self.request(a,"vote",option=item["option"],rev=0)
            self.request(b,"vote",option=item["option"],rev=0)
            state=self.wait_for_winner()
            self.assertTrue(state["importFailed"])
            self.assertEqual(download.call_args.args[:2],("123","4"))
            self.request(a,"retry-pack",rev=0)
            self.assertTrue(self.wait_for_winner()["importFailed"])
            self.assertEqual(download.call_count,2)
        self.request(a,"revote",rev=0)
        self.choose_current(1)

    def test_random_vote_lifecycle(self):
        self.load_example()
        a,b=self.a,self.b
        self.request(b,"random-vote",rev=0,enabled=True,expected=400)
        self.choose_current(0)
        self.request(b,"random-vote",rev=0,enabled="yes",expected=400)
        self.request(b,"random-vote",rev=1,enabled=True,expected=400)
        for _ in range(2):
            state=self.request(b,"random-vote",rev=0,enabled=True)
            self.assertEqual(state["randomVotes"],[b["me"]])
        state=self.request(b,"random-vote",rev=0,enabled=False)
        self.assertEqual(state["randomVotes"],[])
        self.request(b,"random-vote",rev=0,enabled=True)
        self.request(a,"revote",rev=0)
        state=self.choose_current(1)
        self.assertEqual(state["randomVotes"],[])
        self.request(b,"random-vote",rev=1,enabled=True)
        self.request(b,"leave")
        self.assertEqual(self.request(a,"state")["randomVotes"],[])

    def test_shuffle_balances_line_totals(self):
        room=server.ROOMS[self.a["code"]]
        ids=[self.a["me"],self.b["me"]]
        room.roles=[dict(lines=[{}]*size,owner=ids[0]) for size in (1,1,1,1,1,5)]
        for _ in range(10):
            room.random_votes.update(ids)
            room.check_shuffle()
            self.assertEqual([sum(len(r["lines"]) for r in room.roles if r["owner"]==p) for p in ids],[5,5])

    def test_majority_shuffles_manual_assignments(self):
        self.load_example()
        a,b=self.a,self.b
        state=self.choose_current(0)
        ids=[r["id"] for r in state["roles"]]
        for role in ids:
            self.request(a,"claim",rev=0,role=role)
        half=self.request(b,"random-vote",rev=0,enabled=True)
        self.assertEqual({r["owner"] for r in half["roles"]},{a["me"]})
        self.assertEqual(half["shuffleCount"],0)
        result=self.request(a,"random-vote",rev=0,enabled=True)
        self.assertEqual(result["randomVotes"],[])
        self.assertEqual(result["shuffleCount"],1)
        self.assertEqual([r["id"] for r in result["roles"]],ids)
        owners=[r["owner"] for r in result["roles"]]
        self.assertEqual(set(owners),{a["me"],b["me"]})
        self.assertLessEqual(abs(owners.count(a["me"])-owners.count(b["me"])),1)
        self.request(b,"random-vote",rev=0,enabled=True,shuffleCount=0,expected=400)
        self.request(a,"record",rev=0,shuffleCount=0,expected=400)
        self.request(a,"claim",rev=0,shuffleCount=0,role=ids[0],expected=400)
        player=a if owners[0]==a["me"] else b
        freed=self.request(player,"claim",rev=0,shuffleCount=1,role=ids[0])
        self.assertIsNone(freed["roles"][0]["owner"])
        self.request(player,"claim",rev=0,shuffleCount=1,role=ids[0])
        self.assertEqual(self.request(a,"record",rev=0,shuffleCount=1)["phase"],"recording")
        self.request(b,"random-vote",rev=0,enabled=True,shuffleCount=1,expected=400)

    def test_shuffle_majority_tracks_membership(self):
        self.load_example()
        a,b=self.a,self.b
        self.choose_current(0)
        c=self.request(a,"join",name="C")
        d=self.request(a,"join",name="D")
        self.request(c,"random-vote",rev=0,enabled=True)
        state=self.request(b,"random-vote",rev=0,enabled=True)
        self.assertEqual(state["shuffleCount"],0)
        self.request(d,"leave")
        state=self.request(a,"state")
        self.assertEqual(state["shuffleCount"],1)
        self.assertEqual({r["owner"] for r in state["roles"]},{p["me"] for p in (a,b,c)})
        d=self.request(a,"join",name="D")
        for p in (a,b,c):
            state=self.request(p,"random-vote",rev=0,enabled=True,shuffleCount=1)
        self.assertEqual(state["shuffleCount"],2)
        self.assertEqual(len({r["owner"] for r in state["roles"]}),3)
        self.assertTrue(all(r["owner"] in {p["me"] for p in (a,b,c,d)} for r in state["roles"]))

    def test_full_lobby_simultaneous_votes_and_roles(self):
        self.load_example()
        a,b=self.a,self.b
        self.request(a,"join",name=" b ",expected=400)
        players=[a,b]+[self.request(a,"join",name=f"Player {i}") for i in range(10)]
        self.request(a,"join",name="Overflow",expected=400)
        def vote(p):
            return self.request(p,"vote",option="current",rev=0)
        with ThreadPoolExecutor(max_workers=12) as pool:
            replies=list(pool.map(vote,players))
        self.assertEqual(sum(not s["selecting"] for s in replies),1)
        state=self.request(b,"state")
        self.assertEqual(len(state["players"]),12)
        for p in players[:6]:
            state=self.request(p,"random-vote",rev=0,enabled=True)
        self.assertFalse(state["shuffleCount"])
        start=threading.Barrier(6)
        def cast(p):
            start.wait(timeout=5)
            return self.request(p,"random-vote",rev=0,enabled=True,shuffleCount=0,expected=None)
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies=list(pool.map(cast,players[6:]))
        self.assertEqual(sum("error" not in s for s in replies),1)
        state=self.request(b,"state")
        self.assertEqual(state["shuffleCount"],1)
        self.assertEqual(state["randomVotes"],[])
        self.assertEqual(len({r["owner"] for r in state["roles"]}),3)
        self.request(a,"record",rev=0,shuffleCount=1)
        self.request(a,"join",name="Late",expected=400)

    def test_role_click_toggles_and_double_click_releases(self):
        self.load_example()
        a,b=self.a,self.b
        role=self.choose_current(0)["roles"][0]["id"]
        def owner():
            return self.request(a,"state")["roles"][0]["owner"]
        def click(_):
            self.request(b,"claim",role=role,rev=0)
        click(0)
        self.assertEqual(owner(),b["me"])
        self.request(a,"claim",role=role,rev=0,expected=400)
        self.assertEqual(owner(),b["me"])
        click(0)
        self.assertIsNone(owner())
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(click,range(2)))
        self.assertIsNone(owner())
        self.request(a,"claim",role=role,rev=0)
        self.assertEqual(owner(),a["me"])

    def test_host_timeout_race_and_reconnect(self):
        a,b=self.a,self.b
        c=self.request(a,"join",name="C")
        self.request(b,"takeover",expected=400)
        room=server.ROOMS[a["code"]]
        room.players[a["key"]]["seen"]-=25
        def takeover(p):
            return self.request(p,"takeover",expected=None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(takeover,[b,c]))
        self.assertEqual(sum("error" in s for s in outcomes),1)
        host=c if "error" in outcomes[0] else b
        state=self.request(a,"state")
        self.assertEqual(state["host"],host["me"])
        self.request(a,"reset",rev=0,expected=403)
        self.request(host,"kick",id=a["me"],rev=0)
        self.request(a,"state",expected=403)
        self.assertEqual(len(self.request(host,"state")["players"]),2)

    def recording_fixture(self):
        self.load_example()
        state=self.choose_current(0)
        for role in state["roles"]:
            self.request(self.a,"claim",rev=0,role=role["id"])
        self.request(self.a,"record",rev=0)
        role=state["roles"][0]
        audio=server.WORK/"short.wav"
        server.ffmpeg("-f","lavfi","-i","sine=duration=0.25",audio)
        data=dict(rev=0,offset=0,role=role["id"],line=role["lines"][0]["id"])
        return server.ROOMS[self.a["code"]],audio.read_bytes(),data

    def test_bad_take_and_double_submit(self):
        room,audio,data=self.recording_fixture()
        for body,offset in [(b"not a recording",0),(audio,2)]:
            self.request(self.a,"take",body,expected=400,**dict(data,offset=offset))
            self.assertFalse(room.takes)
            self.assertFalse(room.roles[0]["lines"][0]["done"])
        barrier=threading.Barrier(2)
        def save(_):
            barrier.wait(timeout=5)
            return self.request(self.a,"take",audio,expected=None,**data)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(save,range(2)))
        self.assertEqual(sum("error" in s for s in results),1)
        self.assertEqual(list(room.takes),[data["line"]])
        self.assertTrue(room.roles[0]["lines"][0]["done"])

    def test_reset_during_take_processing(self):
        room,audio,data=self.recording_fixture()
        started,finish=threading.Event(),threading.Event()
        process=server.prepare_take
        def hold(*args):
            process(*args)
            started.set()
            self.assertTrue(finish.wait(10))
        with patch.object(server,"prepare_take",side_effect=hold),ThreadPoolExecutor(max_workers=1) as pool:
            late=pool.submit(self.request,self.a,"take",audio,expected=400,**data)
            try:
                self.assertTrue(started.wait(6))
                state=self.request(self.a,"reset",rev=0)
                self.assertTrue(state["selecting"])
                self.request(self.b,"vote",rev=0,option="current",expected=400)
            finally:
                finish.set()
            self.assertIn("error",late.result(timeout=6))
        self.assertFalse(room.takes)
        self.assertFalse(any(x["done"] for r in room.roles for x in r["lines"]))

    def test_claim_and_transfer(self):
        self.load_example()
        a,b=self.a,self.b
        state=self.request(a,"state")
        self.assertEqual(state["clip"]["video"], "HFhX6Ig_RkA")
        r=state["roles"][0]["id"]
        self.choose_current(0)
        def claim(p):
            return self.request(p,"claim",rev=0,role=r,expected=None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(claim,[a,b]))
        self.assertEqual(sum("error" in x for x in results),1)
        self.request(b,"reset",rev=0,expected=403)
        self.request(a,"record",rev=0,expected=400)
        self.request(a,"leave")
        self.assertEqual(self.request(b,"state")["host"],b["me"])

    def test_mid_recording_departure_preserves_takes(self):
        a,b=self.a,self.b
        video=server.WORK/"fixture.mp4"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=3:rate=12","-c:v","libx264",video)
        state=self.prepare_round(video,[("One",0,1,"A"),("Two",1,2,"B"),("One",2,3,"C")])
        c=self.request(a,"join",name="C")
        r,s=state["roles"]
        self.request(a,"pickup",role=r["id"],rev=1,expected=400)
        self.request(a,"claim",role=r["id"],rev=1)
        self.request(b,"claim",role=s["id"],rev=1)
        self.request(a,"record",rev=1)
        take=server.WORK/"tone.wav"
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",take)
        def keep(player,role,index):
            self.request(player,"take",take.read_bytes(),rev=1,offset=0,role=role["id"],line=role["lines"][index]["id"])
        keep(a,r,0)
        self.request(a,"leave")
        state=self.request(b,"state")
        self.assertEqual(state["phase"],"recording")
        self.assertTrue(state["roles"][0]["lines"][0]["done"])
        self.assertEqual(state["roles"][1]["owner"],b["me"])
        self.request(c,"pickup",rev=1,role=s["id"],expected=400)
        keep(b,s,0)
        def pickup(player):
            return self.request(player,"pickup",role=r["id"],rev=1,expected=None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(pickup,[b,c]))
        self.assertEqual(sum("error" in reply for reply in replies),1)
        replacement=b if "error" not in replies[0] else c
        keep(replacement,r,1)
        for _ in range(100):
            state=self.request(b,"state")
            if state["phase"]!="mixing":
                break
            sleep(.05)
        self.assertEqual(state["phase"],"ready")
        self.assertEqual(len(server.ROOMS[b["code"]].takes),3)
        self.assertEqual(self.request(b,"ready",rev=1)["phase"],"ready")
        self.request(c,"leave")
        self.assertEqual(self.request(b,"state")["phase"],"playing")

    def test_mixing_overlaps_gaps_and_clipping(self):
        import wave
        from array import array
        def voice(name,frames,level):
            path=server.WORK/name
            with wave.open(str(path),"wb") as wav:
                wav.setparams((1,2,48000,0,"NONE",""))
                wav.writeframes((array("h",[level])*frames).tobytes())
            return path
        bed=voice("one.wav",72000,20000)
        second=voice("two.wav",48000,15000)
        third=voice("three.wav",12000,-10000)
        path=server.WORK/"timeline.pcm"
        server.timeline(path,[(third,2.5),(second,0.75),(bed,0)])
        pcm=array("h",path.read_bytes())
        self.assertEqual(len(pcm),132000)
        self.assertEqual([pcm[i] for i in (35999,36000,47999,48000,71999,72000,83999,84000,119999,120000)],
                         [20000,32767,32767,32767,32767,15000,15000,0,0,-10000])

    def test_mix_retry_does_not_lose_recordings(self):
        a,b=self.a,self.b
        video=server.WORK/"scene.mp4"
        server.ffmpeg("-f","lavfi","-i","color=size=320x180:duration=2:rate=12","-c:v","libx264",video)
        role=self.prepare_round(video,[("Host",0,1,"Hello")])["roles"][0]
        self.request(a,"claim",role=role["id"],rev=1)
        self.request(a,"record",rev=1)
        audio=server.WORK/"mic.wav"
        server.ffmpeg("-f","lavfi","-i","sine=duration=1",audio)
        def wait_for_mix():
            for _ in range(150):
                state=self.request(a,"state")
                if state["phase"]!="mixing":
                    return state
                sleep(.05)
            self.fail("Mix did not finish")
        with patch.object(server,"timeline",side_effect=OSError("simulated failure")):
            self.request(a,"take",audio.read_bytes(),rev=1,role=role["id"],line=role["lines"][0]["id"],offset=0)
            state=wait_for_mix()
        self.assertEqual(state["phase"],"error")
        self.assertIsNone(state["mix"])
        self.assertTrue(state["roles"][0]["done"])
        self.request(b,"retry",rev=1,expected=403)
        self.request(a,"retry",rev=1)
        state=wait_for_mix()
        self.assertEqual(state["phase"],"ready")
        self.assertTrue(server.FILES[state["mix"]].is_file())
        self.assertEqual(len(server.ROOMS[a["code"]].takes),1)

    def test_mix(self):
        a,b=self.a,self.b
        clip=server.WORK/"fixture.mp4"
        server.ffmpeg("-f","lavfi","-i","testsrc2=size=320x180:duration=4",
                      "-f","lavfi","-i","sine=frequency=200:duration=4","-c:v","libx264",clip)
        state=self.prepare_round(clip,[("One",0,1,""),("Two",1,2,"")],offset=1,duration=2)
        self.assertAlmostEqual(state["clip"]["duration"],2,delta=.08)
        self.assertTrue(max(state["peaks"])>0)
        r,s=state["roles"]
        for player,item in ((a,r),(b,s)):
            self.request(player,"claim",role=item["id"],rev=1)
            item["line"]=item["lines"][0]["id"]
        self.request(a,"record",rev=1)
        for player,item,freq in ((a,r,440),(b,s,720)):
            take=server.WORK/"mic.webm"
            server.ffmpeg("-f","lavfi","-i",f"sine=frequency={freq}:duration=2","-c:a","libopus",take)
            if player==a:
                self.request(b,"take",take.read_bytes(),offset=0,role=r["id"],rev=1,expected=400)
            self.request(player,"take",take.read_bytes(),offset=.00001,role=item["id"],line=item["line"],rev=1)
        for _ in range(100):
            state=self.request(a,"state")
            if state["phase"]!="mixing":
                break
            sleep(.05)
        self.assertEqual(state["phase"],"ready")
        file=server.FILES[state["mix"]]
        streams=subprocess.check_output(["ffprobe","-v","error","-show_entries","stream=codec_name",
                                         "-of","csv=p=0",file]).decode()
        self.assertIn("h264",streams)
        self.assertIn("aac",streams)
        # Measure the two actor frequencies, checking the original soundtrack is absent.
        import math, array
        samples=array.array("h",subprocess.check_output(
            ["ffmpeg","-v","error","-i",file,"-vn","-ar","8000","-ac","1","-f","s16le","-"]))
        def power(hz, section=samples):
            step=math.tau*hz/8000
            return abs(sum(s*complex(math.cos(i*step),math.sin(i*step))
                           for i,s in enumerate(section)))/len(section)
        for freq in (440,720):
            self.assertGreater(power(freq),max(100,10*power(200)))
        self.assertGreater(power(440,samples[:8000]),10*power(440,samples[8000:]))
        self.assertGreater(power(720,samples[8000:]),10*power(720,samples[:8000]))
        self.assertEqual(self.request(a,"ready",rev=1)["phase"],"ready")
        def start_premiere(player):
            last_ready=server.time.time()
            with patch.object(server.time,"time",return_value=last_ready):
                show=self.request(player,"ready",rev=1)
            self.assertEqual(show["phase"],"playing")
            self.assertEqual(show["start"],last_ready+2)
            return show
        show=start_premiere(b)
        self.assertEqual(show["start"],self.request(a,"state")["start"])
        server.ROOMS[a["code"]].start-=10
        self.assertEqual(self.request(b,"state")["phase"],"finished")
        repeat=self.request(a,"replay",rev=1)
        self.assertEqual(repeat["phase"],"ready")
        self.assertIsNone(repeat["start"])
        self.assertTrue(all(not p["ready"] for p in repeat["players"]))
        self.assertEqual(self.request(b,"ready",rev=1)["phase"],"ready")
        start_premiere(a)
        picks=[dict(source="duboff",id="fresh",title="Fresh scene",roleCount=3,lineCount=5)]
        with patch.object(server,"lobby_suggestions",return_value=picks):
            reset=self.request(a,"reset",rev=1)
        self.assertEqual(reset["phase"],"lobby")
        self.assertTrue(reset["selecting"])
        self.assertEqual([o["title"] for o in reset["options"]],[state["clip"]["name"],"Fresh scene"])
        self.assertFalse(reset["votes"])
        self.assertTrue(all(not r["owner"] and not r["done"] and not any(x["done"] for x in r["lines"])
                            for r in reset["roles"]))
        self.assertFalse(file.exists())
        self.assertIsNone(reset["mix"])


if __name__ == "__main__":
    unittest.main()

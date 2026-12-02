from disnake import NotFound
from aiohttp import web
from asyncio import sleep
from string import digits, ascii_letters
from random import choice
from time import time
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from bot import GatekeeperBot

def print_user(user: dict):
    if user.get('discriminator', 0) != "0":
        return f"{user['username']}#{user['discriminator']} ({user.get('id')})"
    else:
        return f"{user['username']} ({user.get('id')})"


class RecieverWebServer():
    def __init__(self, bot):
        self.bot: GatekeeperBot = bot
        self.port = 3824
        self.discord_url = "https://discord.com/api"
        self.web_server = web.Application()
        #self.web_server.add_routes([web.route('*', '/', self.main)])
        self.web_server.add_routes([web.route('*', '/authorize', self.authorize)])
        #self.web_server.add_routes([web.route('*', '/done', self.success)])
        #self.web_server.add_routes([web.route('*', '/error', self.error)])
        #self.web_server.add_routes([web.static('/', "html")])
        self.states = {}

    async def start(self):
        runner = web.AppRunner(self.web_server)
        await runner.setup()
        host = 'localhost'
        await web.TCPSite(runner, host=host, port=self.port).start()
        self.bot.log.info(f"Webserver running on {host}:{self.port}")
        return self.web_server

    # Commented stuff below allows aiohttp to serve the static pages. This is slow, so we used nginx.
    # StaticRoute has since been removed, would need to refactor to make this work again

    # @staticmethod
    # def index_factory(path, filename):
    #     async def static_view(request):
    #         # prefix not needed
    #         route = web.StaticRoute(None, '/', path)
    #         request.match_info['filename'] = filename
    #         return await route.handle(request)
    #     return static_view

    # async def main(self, request):
    #     return web.FileResponse("html/index.html")

    # async def success(self, request):
    #     return web.FileResponse("html/done.html")

    # async def error(self, request):
    #     await self.bot.wait_until_ready()
    #     return web.FileResponse("html/error.html")

    def random_string_generator(self, str_size):
        return ''.join(choice(ascii_letters + digits) for _ in range(str_size))

    async def authorize(self, request: web.Request):
        await self.bot.wait_until_ready()
        
        #Check if user needs to be redirected so a code can be aquired
        if request.query.get("code-required", "false") == "true":
            self.bot.log.debug(request)
            # TODO: We can remove guilds scope as guilds.join response can be used to check whether user is in guild or not.
            scopes = "identify guilds.join"
            state_cookie = self.random_string_generator(21)
            while state_cookie in self.states.keys():
                state_cookie = self.random_string_generator(21)
            self.states[state_cookie] = time()
            url = f"https://discord.com/oauth2/authorize?client_id={self.bot.config['client_id']}&redirect_uri={self.bot.config['server_url']}/authorize&response_type=code&scope={scopes}&state={state_cookie}"
            redirect = web.HTTPSeeOther(url)
            redirect.set_cookie(name="state", value=state_cookie, max_age=600)
            self.bot.log.debug(f"Set cookie with state value {state_cookie}")
            return redirect

        state_cookie = request.cookies.get("state", None)
        returned_state = request.query.get("state", None)
        self.bot.log.debug(f"Recieved code with state query {returned_state}. Cookie returned is {state_cookie}")
        if not state_cookie or not returned_state:
            self.bot.log.debug("Got request with no cookie or return state")
            return web.HTTPSeeOther(self.bot.config['server_url'])
        if state_cookie != returned_state:
            self.bot.log.debug("Got request with mismatching states")
            return web.HTTPSeeOther(self.bot.config['server_url'])
        if state_cookie not in self.states.keys():
            self.bot.log.debug("Got request with bad state")
            return web.HTTPSeeOther(self.bot.config['server_url'])
        del self.states[state_cookie]
            

        #Discord errors return here, redirect to error page if this is the case
        if request.query.get("error", None) is not None:
            err_code = request.query.get("error", "")
            error_description = request.query.get("error_description", "")
            self.bot.log.warning(f"Discord returned error {err_code}: {error_description}")
            return web.HTTPSeeOther(f"{self.bot.config['server_url']}/error?error={err_code}&error_description={error_description}")

        # Get oauth code
        oauth = request.query.get("code", None)
        if oauth is None:
            self.bot.log.debug("No code provided, ignoring")
            return web.Response(body="No code provided", status=400)
        self.bot.log.debug(f"oauth2 code: {oauth[:-5]}[...]")

        # Get access token
        data = {
            "client_id": self.bot.config["client_id"],
            "client_secret": self.bot.config["client_secret"],
            "grant_type": "authorization_code",
            "code": oauth,
            "redirect_uri": f'{self.bot.config["server_url"]}/authorize'
        }

        r = await self.bot.aSession.post(f"{self.discord_url}/oauth2/token", headers={"Content-Type": "application/x-www-form-urlencoded"}, data=data)
        token = await r.json()
        if token.get("error", None) is not None:
            self.bot.log.error(f"Error authorising: {token['error_description']}")
            err_code = ""
            error_description = "Invalid authorization code"
            return web.HTTPSeeOther(f"{self.bot.config['server_url']}/error?error={err_code}&error_description={error_description}")
        masked_token_data = dict(token)
        if 'access_token' in masked_token_data:
            masked_token_data['access_token'] = '<access token>'
        if 'refresh_token' in masked_token_data:
            masked_token_data['refresh_token'] = '<refresh_token>'
        self.bot.log.debug(f"Token data: {masked_token_data}")

        # #Get User Information, mainly ID
        r = await self.bot.aSession.get(f"{self.discord_url}/users/@me", headers={"Authorization": f"Bearer {token['access_token']}"})
        user = await r.json()
        stripped_user = {'id': user.get('id'), 'username': user.get('username')}
        self.bot.log.debug(f"User Details: {stripped_user}")

        g = self.bot.get_guild(int(self.bot.config["guild_id"]))
        if g is None:
            self.bot.log.error("Failed to get guild object")
            err_code = ""
            error_description = "Unable to get guild"
            return web.HTTPSeeOther(f"{self.bot.config['server_url']}/error?error={err_code}&error_description={error_description}")
        
        try:
            member = await g.fetch_member(int(user['id']))
        except NotFound: # User isn't in guild, join them
            self.bot.log.debug(f"User {print_user(user)} not in guild, joining them")
            url = f"{self.discord_url}/v8/guilds/{self.bot.config['guild_id']}/members/{user['id']}"
            headers = {"Authorization": f"Bot {self.bot.config['bot_token']}"}
            self.bot.log.debug(
                f"Joining user {print_user(user)} ({user['id']})")
            data = {"access_token": token["access_token"]}
            join_response = await self.bot.aSession.put(url, headers=headers, json=data)
            # 201 means joined, 204 means already a member
            self.bot.log.debug(f"Join request returned status code {join_response.status}")
            join_json = await join_response.json()
            if join_response.status not in [201, 204] and join_json.get("message", None) is not None:
                err_code = join_json["code"]
                error_description = join_json["message"]
                return web.HTTPSeeOther(f"{self.bot.config['server_url']}/error?error={err_code}&error_description={error_description}")
            
            await sleep(1)
            retry_count = 0
            member = None
            while member is None:
                try:
                    member = await g.fetch_member(int(user['id']))
                except NotFound:
                    retry_count += 1
                    if retry_count >= 5:
                        self.bot.log.error("Failed to fetch member after joining them, cannot assign role!")
                        err_code = ""
                        error_description = "Bot failed to find you in the server. Please try again later."
                        return web.HTTPSeeOther(f"{self.bot.config['server_url']}/error?error={err_code}&error_description={error_description}")
                    await sleep(1)
                    continue
            await self.bot.member_join(member)
            return web.HTTPSeeOther(f"{self.bot.config['server_url']}/done")
        else:
            self.bot.log.debug(f"{print_user(user)} in guild already")
            await self.bot.member_join(member)
            return web.HTTPSeeOther(f"{self.bot.config['server_url']}/done")

import argparse
import asyncio
from datetime import datetime
from functools import partial
import importlib
import logging
from pathlib import Path
import sys

from aiohttp import web
from aiohttp_babel.locale import load_gettext_translations
from aiohttp_babel.locale import set_default_locale
from aiohttp_babel.locale import set_locale_detector
from aiohttp_babel.middlewares import _
from aiohttp_babel.middlewares import babel_middleware
import aiohttp_jinja2
from aiohttp_session import setup as session_setup
from aiohttp_session import SimpleCookieStorage
import aiohttp_session_flash
from aiohttp_session_flash import flash
from jinja2 import FileSystemLoader
from wtforms import BooleanField
from wtforms import DateTimeField
from wtforms import Form
from wtforms import SelectField
from wtforms import StringField
from wtforms import SubmitField
from wtforms.validators import Length
from wtforms.validators import DataRequired
from wtforms.validators import Optional

import recorder.config as config
from recorder.error import error_middleware
from recorder.record import Recorder
from recorder.utils import halt
from recorder.utils import get_asyncio_event_loop
from recorder.utils import _l
from recorder.utils import remove_special_data
from recorder.utils import set_language
from recorder.wakeup import Awakenings

DEFAULT_LANGUAGE = "fr"

routes = web.RouteTableDef()

record = None
wakeup = None

logger = logging.getLogger()
handler = logging.StreamHandler(stream=sys.stdout)
formatter = logging.Formatter("%(asctime)s %(module)s %(levelname)s %(message)s")
handler.setFormatter(formatter)
logger.addHandler(handler)
logger.setLevel(logging.INFO)


def locale_detector(request, locale):
    return locale


def setup_i18n(path: Path, locale):
    set_default_locale(DEFAULT_LANGUAGE)
    locales_dir = Path(path, "recorder/locales", "translations")
    load_gettext_translations(locales_dir, "messages")

    partial_locale_detector = partial(locale_detector, locale=locale)
    set_locale_detector(partial_locale_detector)


def _set_loggers_level(config_loggers: dict, module_path: list):
    # set log level of modules logger
    for lg_name, lg_config in config_loggers.items():
        if isinstance(lg_config, dict):
            module_path.append(lg_name)
            _set_loggers_level(lg_config, module_path)
        elif isinstance(lg_config, str):
            this_module_path = '.'.join(module_path + [lg_name])
            try:
                importlib.import_module(this_module_path)
            except ModuleNotFoundError:
                logger.warning(f"module {this_module_path} not found")
                continue

            level = getattr(logging, lg_config)
            if this_module_path in logging.Logger.manager.loggerDict.keys():
                logging.getLogger(this_module_path).setLevel(level)
        else:
            raise Exception("incorrect type")


async def init():
    global record
    global wakeup

    _set_loggers_level(config.loggers, [])

    record = Recorder()
    wakeup = Awakenings()

    await record.load()
    await wakeup.load()


async def close():
    await record.cancel_recordings()

    await record.save()
    await wakeup.save()


@aiohttp_jinja2.template("index.html")
async def cancel_recording(request):
    id_ = int(request.match_info["id"])
    await request.app.record.cancel_recording(id_)
    return web.HTTPFound(request.app.router["index"].url_for())


@aiohttp_jinja2.template("index.html")
async def cancel_awakening(request):
    id_ = int(request.match_info["id"])
    request.app.wakeup.cancel_awakening(id_)
    return web.HTTPFound(request.app.router["index"].url_for())


@routes.view("/", name="index")
class IndexView(web.View):

    class RecordingForm(Form):
        adapter = SelectField(_l("Enregistreur"), coerce=int)
        channel = SelectField(_l("Chaîne"), coerce=int)
        program_name = StringField(
            _l("Nom du programme"),
            validators=[DataRequired(), Length(min=5, max=128)],
            render_kw={"placeholder": _l("Entrez le nom du programme")}
        )
        begin_date = DateTimeField(
            _l("Date de début"),
            id="begin_date",
            format="%d/%m/%Y %H:%M",
            validators=[Optional()]
        )
        end_date = DateTimeField(
            _l("Date de fin"),
            id="end_date",
            format="%d/%m/%Y %H:%M",
            validators=[DataRequired()]
        )
        shutdown = BooleanField(_l("Extinction"))
        submit = SubmitField(_l("Valider"))

    class AwakeningForm(Form):
        awakening_date = DateTimeField(
            _l("Date de réveil"),
            id="awakening_date",
            format="%d/%m/%Y %H:%M",
            validators=[DataRequired()]
        )
        submit2 = SubmitField(_l("Valider"))

    class ToolsForm(Form):
        shutdown = BooleanField(_l("Extinction"))
        submit3 = SubmitField(_l("Valider"))

    def __init__(self, request):
        super().__init__(request)
        self.recorder = request.app.record
        self.wakeup = request.app.wakeup
        self.adapters_choices = [
            (i, str(i)) for i in range(self.recorder.dvb_adapter_number)
        ]
        self.channels_choices = list(enumerate(self.recorder.get_channels()))

    @aiohttp_jinja2.template("index.html")
    async def post(self):
        form = self.RecordingForm(await self.request.post())
        form.adapter.choices = self.adapters_choices
        form.channel.choices = self.channels_choices
        if form.data["submit"]:
            if form.validate():
                data = remove_special_data(form.data)

                error = False
                begin_date = data["begin_date"]
                if begin_date is None:
                    immediate = True
                    begin_date = datetime.now()
                else:
                    immediate = False
                    if begin_date <= datetime.now():
                        error = True
                        message = _("La date de début doit être dans le futur.")
                end_date = data["end_date"]
                if begin_date >= end_date:
                    error = True
                    message = _("La date de début doit être antérieure à la date de fin.")
                duration = (end_date - begin_date).total_seconds()
                if duration > int(self.recorder.max_duration):
                    error = True
                    message = _("La durée de l'enregistrement est trop longue.")
                if error:
                    flash(self.request, ("danger", message))
                else:
                    adapter = data["adapter"]
                    shutdown = data["shutdown"]
                    channel = self.channels_choices[data["channel"]][1]
                    program_name = data["program_name"]
                    await self.recorder.record(
                        adapter, channel, program_name, immediate,
                        begin_date, end_date, duration, shutdown
                    )
                    message = _(
                        "L'enregistrement de \"{}\" est programmé "
                        "pour le {} à {} pendant {} minutes de \"{}\" "
                        "sur l'enregistreur {}"
                    ).format(
                        program_name, begin_date.strftime("%d/%m/%Y"),
                        begin_date.strftime("%H:%M"), round(duration / 60),
                        channel, adapter
                    )
                    flash(self.request, ("info", message))
                    return web.HTTPFound(self.request.app.router["index"].url_for())
            else:
                flash(self.request, ("danger", _("Le formulaire contient des erreurs.")))

        form2 = self.AwakeningForm(await self.request.post())
        if form2.data["submit2"]:
            if form2.validate():
                data = remove_special_data(form2.data)
                awakening_date = data["awakening_date"]
                self.wakeup.add_awakening(awakening_date)
                return web.HTTPFound(self.request.app.router["index"].url_for())
            else:
                flash(self.request, ("danger", _("Le formulaire contient des erreurs.")))

        form3 = self.ToolsForm(await self.request.post())
        if form3.data["submit3"]:
            if form3.validate():
                data = remove_special_data(form3.data)
                if data["shutdown"]:
                    halt()
            else:
                flash(self.request, ("danger", _("Le formulaire contient des erreurs.")))

        return {
            "form": form, "recordings": self.recorder.get_recordings(),
            "form2": form2, "awakenings": self.wakeup.get_awakenings(),
            "form3": form3
        }

    @aiohttp_jinja2.template("index.html")
    async def get(self,):
        form = self.RecordingForm()
        form.adapter.choices = self.adapters_choices
        form.channel.choices = self.channels_choices

        form2 = self.AwakeningForm()
        form3 = self.ToolsForm()

        return {
            "form": form, "recordings": self.recorder.get_recordings(),
            "form2": form2, "awakenings": self.wakeup.get_awakenings(),
            "form3": form3
        }


async def make_app():
    path = Path(__file__).resolve().parent.parent

    # run a server
    lang = config.general.language
    set_language(lang)
    setup_i18n(path, lang)

    app = web.Application(middlewares=[error_middleware, babel_middleware])

    app.record = record
    app.wakeup = wakeup

    session_setup(app, SimpleCookieStorage())
    app.middlewares.append(aiohttp_session_flash.middleware)

    template_dir = Path(path, "recorder/templates")
    aiohttp_jinja2.setup(
        app,
        loader=FileSystemLoader(template_dir),
        context_processors=(
            aiohttp_session_flash.context_processor,
        )
    )
    jinja2_env = aiohttp_jinja2.get_env(app)
    jinja2_env.globals['_'] = _

    app.router.add_get(
        "/recording/cancel/{id:\d+}/", cancel_recording, name="cancel_recording"
    )
    app.router.add_get(
        "/wakeup/cancel/{id:\d+}/", cancel_awakening, name="cancel_awakening"
    )

    app.router.add_routes(routes)
    static_dir = Path(path, "recorder/static")
    app.router.add_static("/static", static_dir)

    # cors = aiohttp_cors.setup(app, defaults={
    #     "*": aiohttp_cors.ResourceOptions(
    #         allow_credentials=True,
    #         expose_headers="*",
    #         allow_headers="*",
    #     )
    # })
    #
    # # Configure CORS on all routes.
    # for route in list(app.router.routes()):
    #     cors.add(route)

    return app


async def run(config_filename: str):
    config.read(config_filename)

    await init()

    app = await make_app()

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", config.general.port)
    await site.start()
    while True:
        await asyncio.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("-c", "--config", default="config.toml")
    args = parser.parse_args()

    loop = get_asyncio_event_loop()
    asyncio.set_event_loop(loop)
    try:
        logger.info("server started")
        loop.run_until_complete(run(args.config))
    except KeyboardInterrupt:
        pass
    finally:
        loop.run_until_complete(close())
        loop.stop()
        logger.info("server stopped")


if __name__ == "__main__":
    main()

"""Config-Flow: findet das Add-on per Supervisor-Discovery und übernimmt dessen API-Token."""
import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import CONF_TOKEN, CONF_URL, DOMAIN

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL, default="http://localhost:8099"): cv.string,
        vol.Required(CONF_TOKEN): cv.string,
    }
)


class ArlConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._url: str | None = None
        self._token: str = ""

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        """Manuelles Anlegen, falls die Discovery nicht gelaufen ist."""
        if user_input is not None:
            await self.async_set_unique_id("deezer_arl_helper")
            self._abort_if_unique_id_configured(updates=user_input)
            return self.async_create_entry(title="Deezer ARL Helper", data=user_input)
        return self.async_show_form(step_id="user", data_schema=STEP_USER_DATA_SCHEMA)

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        """Das Add-on meldet Host, Port und sein API-Token über die Discovery."""
        cfg = discovery_info.config or {}
        self._url = f"http://{cfg.get('host')}:{cfg.get('port', 8099)}"
        self._token = str(cfg.get("token") or "")
        await self.async_set_unique_id("deezer_arl_helper")
        self._abort_if_unique_id_configured()
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input=None) -> ConfigFlowResult:
        """Bestätigungsseite - ohne Eingabefeld, wenn das Add-on sein Token mitgeliefert hat."""
        if user_input is not None:
            token = str(user_input.get(CONF_TOKEN) or self._token)
            if not token:
                return self.async_abort(reason="missing_credentials")
            return self.async_create_entry(
                title="Deezer ARL Helper",
                data={CONF_URL: self._url, CONF_TOKEN: token},
            )

        if self._token:
            return self.async_show_form(
                step_id="hassio_confirm",
                description_placeholders={"url": self._url or "-"},
            )

        # Fallback für ein Add-on ohne Token in der Discovery (aelter als 0.1.8)
        return self.async_show_form(
            step_id="hassio_confirm",
            data_schema=vol.Schema({vol.Required(CONF_TOKEN, default=self._token): cv.string}),
            description_placeholders={"url": self._url or "-"},
        )

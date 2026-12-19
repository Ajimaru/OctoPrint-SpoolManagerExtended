"""Database model of the plugin's metadata, such as the schema version."""

from peewee import CharField

from octoprint_SpoolManagerExtended.models.BaseModel import BaseModel


class PluginMetaDataModel(BaseModel):
    """A key/value pair of plugin metadata, such as plugin and schema version."""

    KEY_PLUGIN_VERSION = "pluginVersion"
    KEY_DATABASE_SCHEME_VERSION = "databaseSchemeVersion"

    key = CharField(null=False)
    value = CharField(null=False)

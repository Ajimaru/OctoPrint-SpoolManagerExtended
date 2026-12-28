"""Base class of the plugin's database models."""

import datetime

from peewee import AutoField, DateTimeField, FixedCharField, Model, SmallIntegerField

# model definitions -- the standard "pattern" is to define a base model class
# that specifies which database to use.  then, any subclasses will automatically
# use the correct storage.


def make_table_name(model_class):
    """Return the table name of a model: ``spo_`` plus the lower-case class name."""
    model_name = model_class.__name__
    return "spo_" + model_name.lower()


class BaseModel(Model):
    """Base model with an auto id and a creation time; tables get the ``spo_`` prefix."""

    databaseId = AutoField()
    # Set here and not by the database: CURRENT_TIMESTAMP is UTC in SQLite, all other
    # times are local, and SQLite could only add such a default by rebuilding the table.
    created = DateTimeField(default=datetime.datetime.now)
    updated = DateTimeField(default=datetime.datetime.now)  # since V4
    version = SmallIntegerField(null=True)  # since V4
    originator = FixedCharField(
        null=True, max_length=60
    )  # since V4, who created this database entry, username, system, ...

    class Meta:
        table_function = make_table_name
        pass

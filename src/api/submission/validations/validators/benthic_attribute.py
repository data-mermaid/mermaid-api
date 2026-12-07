import uuid

from django.db import connection

from .base import BaseValidator

ATTRIBUTE_CATEGORIES_CACHE = "benthic_attribute_categories"


def normalize_attribute_id(value):
    """Canonical (lowercase) string form of a benthic attribute id, or None if it isn't a UUID."""
    if isinstance(value, uuid.UUID):
        return str(value)
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


class BenthicAttributeCategoryMixin:
    """Look up the top-level benthic category of observation attributes.

    Every attribute is resolved in one recursive query, and the lookup is cached for the
    validation run, so validators that share it query once. Ids that don't exist are cached
    as None, so they are not queried again.
    """

    def get_attribute_categories(self: BaseValidator, collect_record, attribute_ids):
        attribute_ids = {normalize_attribute_id(attr_id) for attr_id in attribute_ids} - {None}
        cache = self.get_run_cache(collect_record, ATTRIBUTE_CATEGORIES_CACHE)
        missing_ids = [attr_id for attr_id in attribute_ids if attr_id not in cache]
        if missing_ids:
            sql = """
                WITH RECURSIVE parents(attribute_id, id, name, parent_id) AS (
                    SELECT id, id, name, parent_id
                    FROM benthic_attribute
                    WHERE id = ANY(%s::uuid[])
                    UNION ALL
                    SELECT p.attribute_id, a.id, a.name, a.parent_id
                    FROM parents p
                    INNER JOIN benthic_attribute a ON a.id = p.parent_id
                )
                SELECT attribute_id, name
                FROM parents
                WHERE parent_id IS NULL
            """
            for attr_id in missing_ids:
                cache[attr_id] = None
            with connection.cursor() as cursor:
                cursor.execute(sql, [missing_ids])
                for attribute_id, name in cursor.fetchall():
                    cache[str(attribute_id)] = name

        return cache

    @staticmethod
    def attribute_category(attribute_id, categories):
        """Category name for an attribute id, or None if the id isn't valid or doesn't exist."""
        attr_id = normalize_attribute_id(attribute_id)
        if attr_id is None:
            return None
        return categories.get(attr_id)

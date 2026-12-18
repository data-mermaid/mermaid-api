import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.gis.geos import Point
from django.test import Client

from api.models import (
    BenthicAttribute,
    CollectRecord,
    Management,
    Notification,
    Profile,
    Project,
    ProjectProfile,
    SampleEvent,
    Site,
    Tag,
)


def _staff(codenames):
    user = get_user_model().objects.create_user(
        username="vt2293", password="x", is_staff=True, is_superuser=False
    )
    for codename in codenames:
        perm = Permission.objects.filter(codename=codename).first()
        if perm:
            user.user_permissions.add(perm)
    return get_user_model().objects.get(pk=user.pk)  # reload perm cache


@pytest.fixture
def client_staff_view_only(db):
    user = _staff(["view_management", "view_notification"])
    client = Client()
    client.force_login(user)
    return client


def _members(project, n=2):
    members = [
        Profile.objects.create(
            email=f"vt2293-{i}@example.invalid", first_name="n", last_name=str(i)
        )
        for i in range(n)
    ]
    for m in members:
        ProjectProfile.objects.create(project=project, profile=m, role=ProjectProfile.READONLY)
    return members


def test_bulk_notification_requires_add_permission(db, client_staff_view_only, project1):
    _members(project1)
    before = Notification.objects.count()
    resp = client_staff_view_only.post(
        "/admin/api/notification/bulk_notification/",
        {"title": "vt2293", "status": "info", "description": "x", "project": str(project1.pk)},
    )
    assert resp.status_code == 403
    assert Notification.objects.count() == before


def test_bulk_notification_allowed_with_add_permission(db, project1):
    user = _staff(["view_notification", "add_notification"])
    client = Client()
    client.force_login(user)
    members = _members(project1)

    before = Notification.objects.count()
    resp = client.post(
        "/admin/api/notification/bulk_notification/",
        {"title": "vt2293", "status": "info", "description": "x", "project": str(project1.pk)},
    )
    assert resp.status_code == 200
    assert Notification.objects.count() == before + len(members)


def _sample_event(project, management, country1, reef_type1, reef_zone1, reef_exposure1):
    site = Site.objects.create(
        project=project,
        name="vt2293-site",
        location=Point(0, 0),
        country=country1,
        reef_type=reef_type1,
        reef_zone=reef_zone1,
        exposure=reef_exposure1,
    )
    return SampleEvent.objects.create(site=site, management=management)


def test_delete_view_does_not_reassign_without_delete_permission(
    db, client_staff_view_only, project1, country1, reef_type1, reef_zone1, reef_exposure1
):
    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    replacement = Management.objects.create(name="vt2293-A2", project=project1)
    se = _sample_event(project1, mgmt, country1, reef_type1, reef_zone1, reef_exposure1)

    resp = client_staff_view_only.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": str(replacement.pk), "post": "yes"},
    )
    assert resp.status_code == 403  # delete denied
    se.refresh_from_db()
    assert se.management_id == mgmt.id  # NOT reassigned
    assert Management.objects.filter(pk=mgmt.pk).exists()


def test_delete_view_rejects_cross_project_replacement(
    db, project1, project2, country1, reef_type1, reef_zone1, reef_exposure1
):
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    foreign = Management.objects.create(name="vt2293-B", project=project2)  # different project
    se = _sample_event(project1, mgmt, country1, reef_type1, reef_zone1, reef_exposure1)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": str(foreign.pk), "post": "yes"},
    )
    assert resp.status_code == 302
    assert resp.url == f"/admin/api/management/{mgmt.pk}/delete/"
    se.refresh_from_db()
    assert se.management_id == mgmt.id  # cross-project replacement rejected, not applied
    assert Management.objects.filter(pk=mgmt.pk).exists()


def test_delete_view_rejects_self_as_replacement(
    db, project1, country1, reef_type1, reef_zone1, reef_exposure1
):
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    se = _sample_event(project1, mgmt, country1, reef_type1, reef_zone1, reef_exposure1)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": str(mgmt.pk), "post": "yes"},  # itself
    )
    assert resp.status_code == 302
    assert resp.url == f"/admin/api/management/{mgmt.pk}/delete/"
    se.refresh_from_db()
    assert se.management_id == mgmt.id
    assert Management.objects.filter(pk=mgmt.pk).exists()


def test_delete_view_replaces_and_deletes_on_valid_request(
    db, project1, country1, reef_type1, reef_zone1, reef_exposure1
):
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    replacement = Management.objects.create(name="vt2293-A2", project=project1)
    se = _sample_event(project1, mgmt, country1, reef_type1, reef_zone1, reef_exposure1)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": str(replacement.pk), "post": "yes"},
    )
    assert resp.status_code == 302
    assert not Management.objects.filter(pk=mgmt.pk).exists()  # deleted
    se.refresh_from_db()
    assert se.management_id == replacement.pk  # reassigned to the replacement


def _collect_record(project, mgmt):
    owner = Profile.objects.create(
        email=f"vt2293-cr-{mgmt.pk}@example.invalid", first_name="cr", last_name="owner"
    )
    return CollectRecord.objects.create(
        project=project,
        profile=owner,
        data={"sample_event": {"management": str(mgmt.pk)}},
    )


def test_delete_view_rejecting_replacement_keeps_management_with_crs_only(db, project1, project2):
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    foreign = Management.objects.create(name="vt2293-B", project=project2)
    cr = _collect_record(project1, mgmt)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": str(foreign.pk), "post": "yes"},
    )
    assert resp.status_code == 302
    assert Management.objects.filter(pk=mgmt.pk).exists()  # not deleted
    cr.refresh_from_db()
    assert cr.data["sample_event"]["management"] == str(mgmt.pk)  # not reassigned


def test_delete_view_requires_replacement_for_cr_only_with_candidate(db, project1):
    # Collect records reference it and the project has another management to point them
    # at, so a blank replacement is rejected rather than blanking the CRs.
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    Management.objects.create(name="vt2293-A2", project=project1)  # same-project candidate
    cr = _collect_record(project1, mgmt)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": "", "post": "yes"},
    )
    assert resp.status_code == 302
    assert Management.objects.filter(pk=mgmt.pk).exists()  # not deleted
    cr.refresh_from_db()
    assert cr.data["sample_event"]["management"] == str(mgmt.pk)  # not blanked


def test_delete_view_deletes_cr_only_management_without_candidate(db, project1):
    # Only collect records reference it and the project has no other management to
    # reassign to. Requiring a replacement here would make the management undeletable,
    # so the delete proceeds and blanks the CR management (card 2293).
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    cr = _collect_record(project1, mgmt)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/",
        {"replacement_obj": "", "post": "yes"},
    )
    assert resp.status_code == 302
    assert not Management.objects.filter(pk=mgmt.pk).exists()  # deleted
    cr.refresh_from_db()
    assert cr.data["sample_event"]["management"] == ""  # blanked


def test_delete_view_rejects_non_uuid_replacement_without_500(
    db, project1, country1, reef_type1, reef_zone1, reef_exposure1
):
    # A non-UUID replacement_obj must not reach the pk lookup (which raises ValidationError
    # -> 500); it redirects back with the error, preserving the query string (_popup etc.).
    user = _staff(["view_management", "delete_management"])
    client = Client()
    client.force_login(user)

    mgmt = Management.objects.create(name="vt2293-A", project=project1)
    se = _sample_event(project1, mgmt, country1, reef_type1, reef_zone1, reef_exposure1)

    resp = client.post(
        f"/admin/api/management/{mgmt.pk}/delete/?_popup=1",
        {"replacement_obj": "not-a-uuid", "post": "yes"},
    )
    assert resp.status_code == 302  # not 500
    assert resp.url == f"/admin/api/management/{mgmt.pk}/delete/?_popup=1"  # query string kept
    se.refresh_from_db()
    assert se.management_id == mgmt.id
    assert Management.objects.filter(pk=mgmt.pk).exists()


def test_attribute_delete_view_denies_reassignment_without_delete_permission(
    db, benthic_attribute_1, benthic_attribute_2
):
    # Same pre-existing gap as ManagementAdmin: AttributeAdmin.delete_view reassigned
    # observations/collect records before super() checked delete permission.
    user = _staff(["view_benthicattribute"])
    client = Client()
    client.force_login(user)

    resp = client.post(
        f"/admin/api/benthicattribute/{benthic_attribute_1.pk}/delete/",
        {"replacement_obj": str(benthic_attribute_2.pk), "post": "yes"},
    )
    assert resp.status_code == 403  # delete denied
    assert BenthicAttribute.objects.filter(pk=benthic_attribute_1.pk).exists()


def test_tag_delete_view_denies_retag_without_delete_permission(db):
    proj = Project.objects.create(name="vt2293-tagproj")
    tag = Tag.objects.create(name="vt2293-tag")
    replacement = Tag.objects.create(name="vt2293-tag2")
    proj.tags.add(tag)

    user = _staff(["view_tag"])
    client = Client()
    client.force_login(user)

    resp = client.post(
        f"/admin/api/tag/{tag.pk}/delete/",
        {"replacement_obj": str(replacement.pk), "post": "yes"},
    )
    assert resp.status_code == 403  # delete denied
    assert Tag.objects.filter(pk=tag.pk).exists()
    assert list(proj.tags.all()) == [tag]  # not retagged


def test_tag_delete_view_blank_replacement_adds_no_empty_tag(db):
    proj = Project.objects.create(name="vt2293-tagproj")
    tag = Tag.objects.create(name="vt2293-tag")
    proj.tags.add(tag)

    user = _staff(["view_tag", "delete_tag"])
    client = Client()
    client.force_login(user)

    resp = client.post(
        f"/admin/api/tag/{tag.pk}/delete/",
        {"replacement_obj": "", "post": "yes"},
    )
    assert resp.status_code == 302
    assert not Tag.objects.filter(pk=tag.pk).exists()  # deleted
    assert not Tag.objects.filter(name="").exists()  # no blank tag created
    assert proj.tags.count() == 0

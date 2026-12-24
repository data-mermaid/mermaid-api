from django.core.management.base import BaseCommand

from api.utils.project import orphaned_images


class Command(BaseCommand):
    help = "Deletes orphaned Images (not used by any collect record, submitted sample unit or observation)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Only show which images would be deleted, without actually deleting.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        self.stdout.write("Finding orphaned images...")

        images = orphaned_images()
        count = images.count()

        if count == 0:
            self.stdout.write("No orphaned images found.")
            return

        if dry_run:
            self.stdout.write(f"Dry run: {count} orphaned images would be deleted:")
            for image in images.iterator():
                self.stdout.write(f"- Image ID: {image.id}, name: {image.name or 'Unnamed'}")
        else:
            self.stdout.write(f"Deleting {count} orphaned images...")
            for image in images.iterator():
                self.stdout.write(
                    f"- Deleting image ID: {image.id}, name: {image.name or 'Unnamed'}"
                )
                # file cleanup happens via signal
                image.delete()

            self.stdout.write("Orphaned images cleanup completed.")

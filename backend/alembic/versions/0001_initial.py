"""Initial schema, portable across SQLite, Microsoft SQL Server and PostgreSQL.

Geometries are WKB in binary columns, timestamps naive UTC, JSON as the generic JSON type
(see app/dbtypes.py). Replaces the earlier PostGIS-only migrations 0001-0004.

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import app.dbtypes


revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('admin_regions',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('iso_a2', sa.String(length=2), nullable=True),
    sa.Column('iso_3166_2', sa.String(length=10), nullable=True),
    sa.Column('name', sa.UnicodeText(), nullable=False),
    sa.Column('region_type', sa.UnicodeText(), nullable=True),
    sa.Column('country_name', sa.UnicodeText(), nullable=True),
    sa.Column('geom', app.dbtypes.Geometry(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_admin_regions_iso_a2'), 'admin_regions', ['iso_a2'], unique=False)
    op.create_table('countries',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('iso_a2', sa.String(length=2), nullable=True),
    sa.Column('iso_a3', sa.String(length=3), nullable=True),
    sa.Column('name', sa.UnicodeText(), nullable=False),
    sa.Column('geom', app.dbtypes.Geometry(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_countries_iso_a2'), 'countries', ['iso_a2'], unique=False)
    op.create_index(op.f('ix_countries_iso_a3'), 'countries', ['iso_a3'], unique=False)
    op.create_table('events',
    sa.Column('seq', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('event_id', sa.Uuid(), nullable=False),
    sa.Column('type', sa.String(length=50), nullable=False),
    sa.Column('image_id', sa.Uuid(), nullable=False),
    sa.Column('occurred_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('published_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.PrimaryKeyConstraint('seq'),
    sa.UniqueConstraint('event_id')
    )
    op.create_index(op.f('ix_events_image_id'), 'events', ['image_id'], unique=False)
    op.create_index(op.f('ix_events_occurred_at'), 'events', ['occurred_at'], unique=False)
    op.create_index(op.f('ix_events_type'), 'events', ['type'], unique=False)
    op.create_table('images',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('source', sa.Enum('folder', 'upload', name='image_source', native_enum=False, length=20), nullable=False),
    sa.Column('source_path', sa.Unicode(length=800), nullable=True),
    sa.Column('original_filename', sa.UnicodeText(), nullable=False),
    sa.Column('file_hash', sa.String(length=64), nullable=False),
    sa.Column('file_size', sa.BigInteger(), nullable=False),
    sa.Column('file_mtime', sa.Float(), nullable=True),
    sa.Column('storage_key', sa.UnicodeText(), nullable=False),
    sa.Column('mime_type', sa.String(length=100), nullable=False),
    sa.Column('status', sa.Enum('detected', 'processing', 'completed', 'needs_review', 'failed', 'duplicate', name='image_status', native_enum=False, length=20), nullable=False),
    sa.Column('method', sa.Enum('metadata', 'exif', 'ocr', 'visual', 'manual', name='location_method', native_enum=False, length=20), nullable=True),
    sa.Column('confidence', sa.Float(), nullable=True),
    sa.Column('footprint', app.dbtypes.Geometry(), nullable=True),
    sa.Column('duplicate_of', sa.Uuid(), nullable=True),
    sa.Column('error_message', sa.UnicodeText(), nullable=True),
    sa.Column('location_label', sa.UnicodeText(), nullable=True),
    sa.Column('latitude', sa.Float(), nullable=True),
    sa.Column('longitude', sa.Float(), nullable=True),
    sa.Column('place_name', sa.UnicodeText(), nullable=True),
    sa.Column('address', sa.JSON(), nullable=True),
    sa.Column('post_action_done', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('post_action_path', sa.UnicodeText(), nullable=True),
    sa.Column('detected_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.Column('processed_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('created_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.Column('updated_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.CheckConstraint('confidence IS NULL OR (confidence >= 0 AND confidence <= 1)', name='ck_images_confidence'),
    sa.ForeignKeyConstraint(['duplicate_of'], ['images.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_images_duplicate_of'), 'images', ['duplicate_of'], unique=False)
    op.create_index(op.f('ix_images_file_hash'), 'images', ['file_hash'], unique=False)
    op.create_index(op.f('ix_images_method'), 'images', ['method'], unique=False)
    op.create_index(op.f('ix_images_source_path'), 'images', ['source_path'], unique=False)
    op.create_index(op.f('ix_images_status'), 'images', ['status'], unique=False)
    op.create_index('uq_images_original_hash', 'images', ['file_hash'], unique=True, sqlite_where=sa.text("status <> 'duplicate'"), mssql_where=sa.text("status <> 'duplicate'"), postgresql_where=sa.text("status <> 'duplicate'"))
    op.create_table('watcher_state',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('watch_folder', sa.UnicodeText(), nullable=True),
    sa.Column('mode', sa.String(length=20), nullable=True),
    sa.Column('post_process_action', sa.String(length=20), nullable=True),
    sa.Column('folder_available', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('last_scan_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('last_error', sa.UnicodeText(), nullable=True),
    sa.Column('last_error_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('files_seen', sa.Integer(), server_default='0', nullable=False),
    sa.Column('files_queued', sa.Integer(), server_default='0', nullable=False),
    sa.Column('files_pending', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rescan_requested_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('started_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('heartbeat_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('image_countries',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('image_id', sa.Uuid(), nullable=False),
    sa.Column('iso_a2', sa.String(length=2), nullable=True),
    sa.Column('iso_a3', sa.String(length=3), nullable=True),
    sa.Column('country_name', sa.UnicodeText(), nullable=False),
    sa.Column('coverage', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['image_id'], ['images.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_image_countries_image_id'), 'image_countries', ['image_id'], unique=False)
    op.create_index(op.f('ix_image_countries_iso_a2'), 'image_countries', ['iso_a2'], unique=False)
    op.create_index(op.f('ix_image_countries_iso_a3'), 'image_countries', ['iso_a3'], unique=False)
    op.create_table('local_users',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('username', sa.Unicode(length=255), nullable=False),
    sa.Column('display_name', sa.Unicode(length=255), nullable=True),
    sa.Column('email', sa.Unicode(length=255), nullable=True),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('password_changed_at', app.dbtypes.UTCDateTime(), nullable=True),
    sa.Column('created_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('username')
    )
    op.create_table('user_access',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('username', sa.Unicode(length=255), nullable=False),
    sa.Column('display_name', sa.Unicode(length=255), nullable=True),
    sa.Column('email', sa.Unicode(length=255), nullable=True),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('granted_by', sa.Unicode(length=255), nullable=True),
    sa.Column('granted_at', app.dbtypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('username')
    )


def downgrade() -> None:
    op.drop_table('user_access')
    op.drop_table('local_users')
    op.drop_index(op.f('ix_image_countries_iso_a3'), table_name='image_countries')
    op.drop_index(op.f('ix_image_countries_iso_a2'), table_name='image_countries')
    op.drop_index(op.f('ix_image_countries_image_id'), table_name='image_countries')
    op.drop_table('image_countries')
    op.drop_table('watcher_state')
    op.drop_index('uq_images_original_hash', table_name='images', sqlite_where=sa.text("status <> 'duplicate'"), mssql_where=sa.text("status <> 'duplicate'"), postgresql_where=sa.text("status <> 'duplicate'"))
    op.drop_index(op.f('ix_images_status'), table_name='images')
    op.drop_index(op.f('ix_images_source_path'), table_name='images')
    op.drop_index(op.f('ix_images_method'), table_name='images')
    op.drop_index(op.f('ix_images_file_hash'), table_name='images')
    op.drop_index(op.f('ix_images_duplicate_of'), table_name='images')
    op.drop_table('images')
    op.drop_index(op.f('ix_events_type'), table_name='events')
    op.drop_index(op.f('ix_events_occurred_at'), table_name='events')
    op.drop_index(op.f('ix_events_image_id'), table_name='events')
    op.drop_table('events')
    op.drop_index(op.f('ix_countries_iso_a3'), table_name='countries')
    op.drop_index(op.f('ix_countries_iso_a2'), table_name='countries')
    op.drop_table('countries')
    op.drop_index(op.f('ix_admin_regions_iso_a2'), table_name='admin_regions')
    op.drop_table('admin_regions')

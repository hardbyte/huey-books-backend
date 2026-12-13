from alembic_utils.pg_function import PGFunction

collection_legacy_default = PGFunction(
    schema="public",
    signature="collection_legacy_default()",
    definition="""returns trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp
    AS $function$
    BEGIN
        IF NEW.school_id IS NOT NULL THEN
            PERFORM 1 FROM public.schools
            WHERE wriveted_identifier = NEW.school_id FOR UPDATE;
        END IF;
        IF NEW.is_default IS NULL THEN
            IF NEW.school_id IS NULL THEN
                NEW.is_default := false;
            ELSE
                IF EXISTS (SELECT 1 FROM public.collections WHERE school_id = NEW.school_id) THEN
                    RAISE EXCEPTION 'Legacy collection writer requires an empty library'
                        USING ERRCODE = '23514';
                END IF;
                NEW.is_default := true;
            END IF;
        END IF;
        RETURN NEW;
    END;
    $function$""",
)

public_encode_uri_component = PGFunction(
    schema="public",
    signature="encode_uri_component(text)",
    definition="returns text\n LANGUAGE sql\n IMMUTABLE STRICT\nAS $function$\n    select string_agg(\n        case\n            when bytes > 1 or c !~ '[0-9a-zA-Z_.!~*''()-]+' then\n                regexp_replace(encode(convert_to(c, 'utf-8')::bytea, 'hex'), '(..)', E'%\\\\1', 'g')\n            else\n                c\n        end,\n        ''\n    )\n    from (\n        select c, octet_length(c) bytes\n        from regexp_split_to_table($1, '') c\n    ) q;\n$function$",
)

update_edition_title = PGFunction(
    schema="public",
    signature="update_edition_title()",
    definition="""returns trigger LANGUAGE plpgsql
    AS $function$
    BEGIN
    UPDATE public.editions
    SET title = COALESCE(NEW.edition_title, (SELECT title FROM public.works WHERE id = NEW.work_id))
    WHERE id = NEW.id;
    RETURN NULL;
    END;
    $function$
    """,
)

update_edition_title_from_work = PGFunction(
    schema="public",
    signature="update_edition_title_from_work()",
    definition="""returns trigger LANGUAGE plpgsql
    AS $function$
    BEGIN
        UPDATE public.editions SET title = COALESCE(edition_title, NEW.title)
        WHERE work_id = NEW.id;
        RETURN NULL;
    END;
    $function$""",
)

update_collections_function = PGFunction(
    schema="public",
    signature="update_collections_function()",
    definition="""returns trigger LANGUAGE plpgsql
      AS $function$
        BEGIN
        UPDATE collections
        SET updated_at = NOW()
        WHERE collections.id = NEW.collection_id;
        RETURN NEW;
      END;
      $function$
    """,
)

refresh_search_index = PGFunction(
    schema="public",
    signature="refresh_search_index()",
    definition="""returns void LANGUAGE plpgsql SECURITY DEFINER
      SET search_path = pg_catalog, pg_temp
      AS $function$
        DECLARE snapshot_at timestamptz := statement_timestamp();
        BEGIN
          REFRESH MATERIALIZED VIEW CONCURRENTLY public.search_view_v1;
          INSERT INTO public.search_index_refreshes(index_name, source_snapshot_at, refreshed_at)
          VALUES ('search_view_v1', snapshot_at, clock_timestamp())
          ON CONFLICT (index_name) DO UPDATE
          SET source_snapshot_at = EXCLUDED.source_snapshot_at,
              refreshed_at = EXCLUDED.refreshed_at;
          REFRESH MATERIALIZED VIEW CONCURRENTLY public.work_collection_frequency;
          INSERT INTO public.search_index_refreshes(index_name, source_snapshot_at, refreshed_at)
          VALUES ('work_collection_frequency', snapshot_at, clock_timestamp())
          ON CONFLICT (index_name) DO UPDATE
          SET source_snapshot_at = EXCLUDED.source_snapshot_at,
              refreshed_at = EXCLUDED.refreshed_at;
        END;
      $function$
    """,
)

refresh_search_view_v1_function = PGFunction(
    schema="public",
    signature="refresh_search_view_v1_function()",
    # SECURITY DEFINER: only an MV's owner may REFRESH it, and the MV is owned by
    # the migration role, not the cloudrun runtime role. The body runs a fixed,
    # fully-qualified statement, so definer rights carry no injection surface.
    definition="""returns trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public
      AS $function$
        BEGIN
        REFRESH MATERIALIZED VIEW public.search_view_v1;
        RETURN NEW;
      END;
      $function$
    """,
)

refresh_recommendable_editions_function = PGFunction(
    schema="public",
    signature="refresh_recommendable_editions_function()",
    definition="""returns void LANGUAGE plpgsql SECURITY DEFINER
      SET search_path = pg_catalog, pg_temp
      AS $function$
        DECLARE snapshot_at timestamptz := statement_timestamp();
        BEGIN
          REFRESH MATERIALIZED VIEW CONCURRENTLY public.recommendable_editions;
          INSERT INTO public.search_index_refreshes(index_name, source_snapshot_at, refreshed_at)
          VALUES ('recommendable_editions', snapshot_at, clock_timestamp())
          ON CONFLICT (index_name) DO UPDATE
          SET source_snapshot_at = EXCLUDED.source_snapshot_at,
              refreshed_at = EXCLUDED.refreshed_at;
        END;
      $function$
    """,
)

refresh_work_collection_frequency_view_function = PGFunction(
    schema="public",
    signature="refresh_work_collection_frequency_view_function()",
    # SECURITY DEFINER: see refresh_recommendable_editions_function — the runtime
    # role isn't the MV owner, and the body is a fixed, fully-qualified statement.
    definition="""returns trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public
      AS $function$
        BEGIN
        REFRESH MATERIALIZED VIEW public.work_collection_frequency;
        RETURN NEW;
      END;
      $function$
    """,
)

notify_flow_event_function = PGFunction(
    schema="public",
    signature="notify_flow_event()",
    definition="""returns trigger LANGUAGE plpgsql
      AS $function$
        BEGIN
        -- Notify on session state changes with comprehensive event data
        IF TG_OP = 'INSERT' THEN
            PERFORM pg_notify(
                'flow_events',
                json_build_object(
                    'event_type', 'session_started',
                    'session_id', NEW.id,
                    'flow_id', NEW.flow_id,
                    'user_id', NEW.user_id,
                    'current_node', NEW.current_node_id,
                    'status', NEW.status,
                    'revision', NEW.revision,
                    'timestamp', extract(epoch from NEW.started_at)
                )::text
            );
            RETURN NEW;
        ELSIF TG_OP = 'UPDATE' THEN
            -- Only notify on significant state changes (use IS DISTINCT FROM for NULL-safe comparison)
            IF OLD.current_node_id IS DISTINCT FROM NEW.current_node_id
               OR OLD.status IS DISTINCT FROM NEW.status
               OR OLD.revision IS DISTINCT FROM NEW.revision THEN
                PERFORM pg_notify(
                    'flow_events',
                    json_build_object(
                        'event_type', CASE
                            WHEN OLD.status IS DISTINCT FROM NEW.status THEN 'session_status_changed'
                            WHEN OLD.current_node_id IS DISTINCT FROM NEW.current_node_id THEN 'node_changed'
                            ELSE 'session_updated'
                        END,
                        'session_id', NEW.id,
                        'flow_id', NEW.flow_id,
                        'user_id', NEW.user_id,
                        'current_node', NEW.current_node_id,
                        'previous_node', OLD.current_node_id,
                        'status', NEW.status,
                        'previous_status', OLD.status,
                        'revision', NEW.revision,
                        'previous_revision', OLD.revision,
                        'timestamp', extract(epoch from NEW.last_activity_at)
                    )::text
                );
            END IF;
            RETURN NEW;
        ELSIF TG_OP = 'DELETE' THEN
            PERFORM pg_notify(
                'flow_events',
                json_build_object(
                    'event_type', 'session_deleted',
                    'session_id', OLD.id,
                    'flow_id', OLD.flow_id,
                    'user_id', OLD.user_id,
                    'timestamp', extract(epoch from NOW())
                )::text
            );
            RETURN OLD;
        END IF;
        RETURN NULL;
      END;
      $function$
    """,
)

# Full-text search maintenance for CMS content
cms_content_tsvector_update = PGFunction(
    schema="public",
    signature="cms_content_tsvector_update()",
    definition="""returns trigger LANGUAGE plpgsql
      AS $function$
        BEGIN
            NEW.search_document := to_tsvector(
                'english',
                coalesce(NEW.content->>'text','') || ' ' ||
                coalesce(NEW.content->>'setup','') || ' ' ||
                coalesce(NEW.content->>'punchline','') || ' ' ||
                coalesce(NEW.content->>'question','') || ' ' ||
                coalesce(array_to_string(NEW.tags, ' '), '')
            );
            RETURN NEW;
        END;
      $function$
    """,
)

require_education_unit_school = PGFunction(
    schema="public",
    signature="require_education_unit_school()",
    definition="""returns trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp
    AS $function$
    DECLARE
        target_kind text;
    BEGIN
        IF NEW.school_id IS NULL THEN
            RETURN NEW;
        END IF;
        IF TG_ARGV[0] = 'wriveted_identifier' THEN
            SELECT kind INTO target_kind FROM public.schools
            WHERE wriveted_identifier = NEW.school_id;
        ELSE
            SELECT kind INTO target_kind FROM public.schools
            WHERE id = NEW.school_id;
        END IF;
        IF target_kind IS DISTINCT FROM 'school' THEN
            RAISE EXCEPTION
                'Table % cannot reference school % because it is a % row, not an education unit',
                TG_TABLE_NAME, NEW.school_id, target_kind
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $function$""",
)

# While readers.parent_id is still written (by older revisions during a rollout
# and by code that creates children), mirror it into reader_guardians so the
# guardian table is the single source of truth for who looks after a child.
mirror_reader_parent_to_guardians = PGFunction(
    schema="public",
    signature="mirror_reader_parent_to_guardians()",
    definition="""returns trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp
    AS $function$
    BEGIN
        IF TG_OP = 'UPDATE' AND OLD.parent_id IS NOT NULL
           AND OLD.parent_id IS DISTINCT FROM NEW.parent_id THEN
            DELETE FROM public.reader_guardians
            WHERE reader_id = NEW.id AND user_id = OLD.parent_id;
        END IF;
        IF NEW.parent_id IS NOT NULL THEN
            INSERT INTO public.reader_guardians (reader_id, user_id, added_by)
            VALUES (NEW.id, NEW.parent_id, NEW.parent_id)
            ON CONFLICT (reader_id, user_id) DO NOTHING;
        END IF;
        RETURN NULL;
    END;
    $function$""",
)

# Grouped rule tables — subject × action → … → probe

_Built from `subject_matrix.tsv` and the probe classification in `QA/py/tests/probe_recipes.py` (branch `feature/subject-action-probe`). Each table adds one dimension; rows with identical cells are folded into one group._

Symbols: `✓` allowed, `✗` 403, `403·nt` 403 no token (FastAPI dependency), `404`, `filt` silently filtered. Three symbols = PRIVATE PUBLIC OPEN. Several answers in one cell, separated by ` / `, mean the rule is **not** decided by the columns of that table alone. Empty cell = subject/relation not applicable.

## 1. Subject × action  (9 groups for 9 rows)

Every answer a subject can get for an action, whatever the resource, relation or access level.

| # | action | ANONYMOUS | USER | USERS_ADMIN | APP_ADMIN | n entry points |
|---|---|---|---|---|---|---|
| 1 | ADMINISTRATE | ✗ / 403·nt | ✓ / ✗ / 404 / filt | ✗ / 404 / filt | ✓ | 28 |
| 2 | ADMINISTRATE_APP | 403·nt | ✗ | ✗ | ✓ | 7 |
| 3 | ADMINISTRATE_USERS | ✗ / 403·nt | ✗ / filt | ✓ | ✓ | 11 |
| 4 | ANNOTATE | ✗ / 403·nt | ✓ / ✗ | ✗ | ✓ | 11 |
| 5 | EXPORT | 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 6 |
| 6 | EXPORT_FULL | 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 4 |
| 7 | READ | ✓ / ✗ / 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 28 |
| 8 | none | ✓ | ✓ | ✓ | ✓ | 27 |
| 9 | require_user | ✓ / ✗ / 403·nt | ✓ | ✓ | ✓ | 34 |

## 2. Subject × action × resource  (14 groups for 17 rows)

Same, split by resource kind. `(set)` = several projects, each must pass.

| # | action | resource | ANONYMOUS | USER | USERS_ADMIN | APP_ADMIN | n entry points |
|---|---|---|---|---|---|---|---|
| 1 | ADMINISTRATE | project | ✗ / 403·nt | ✓ / ✗ | ✗ | ✓ | 12 |
| 2 | ADMINISTRATE | projects (set) | 403·nt | ✓ / ✗ / 404 / filt | ✗ / 404 / filt | ✓ | 11 |
| 3 | ADMINISTRATE | projects (of the parents) (set) · object_set (set) | 403·nt | ✓ / ✗ | ✗ | ✓ | 5 |
| 4 | ADMINISTRATE_APP | global | 403·nt | ✗ | ✗ | ✓ | 7 |
| 5 | ADMINISTRATE_USERS | global | ✗ / 403·nt | ✗ / filt | ✓ | ✓ | 11 |
| 6 | ANNOTATE | project | ✗ / 403·nt | ✓ / ✗ | ✗ | ✓ | 9 |
| 7 | ANNOTATE | object_set (set) | 403·nt | ✓ / ✗ | ✗ | ✓ | 2 |
| 8 | EXPORT | projects (set) | 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 6 |
| 9 | EXPORT_FULL | projects (set) | 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 4 |
| 10 | READ | projects (set) · project | ✓ / ✗ / 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 14 |
| 11 | READ | job · object_set (set) | 403·nt | ✓ / ✗ | ✓ / ✗ | ✓ | 9 |
| 12 | READ | project (of the entity) | ✓ / ✗ | ✓ / ✗ | ✓ / ✗ | ✓ | 5 |
| 13 | none | none | ✓ | ✓ | ✓ | ✓ | 27 |
| 14 | require_user | none | ✓ / ✗ / 403·nt | ✓ | ✓ | ✓ | 34 |

## 3. Subject × action × relation × resource  (20 groups for 156 rows)

Relation = privilege on one project; `USER` alone = no relation (resource is not a project or a job). Sets of projects and jobs have extra relations, in 3a / 3b. Entry points with the same answers in every column are one group.

| # | action | resource | ANONYMOUS | USER:none | USER:View | USER:Annotate | USER:Manage | USERS_ADMIN | APP_ADMIN | USER | n entry points |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | ADMINISTRATE | projects (set) · project · projects (of the parents) (set) · object_set (set) | 403·nt | ✗ | ✗ | ✗ | ✓ | ✗ | ✓ |  | 23 |
| 2 | ADMINISTRATE | projects (set) | 403·nt | 404 | 404 | 404 | ✓ | 404 | ✓ |  | 2 |
| 3 | ADMINISTRATE | projects (set) | 403·nt | filt | filt | filt | ✓ | filt | ✓ |  | 2 |
| 4 | ADMINISTRATE | project | ✗ | ✗ | ✗ | ✗ | ✓ | ✗ | ✓ |  | 1 |
| 5 | ADMINISTRATE_APP | global | 403·nt |  |  |  |  | ✗ | ✓ | ✗ | 7 |
| 6 | ADMINISTRATE_USERS | global | 403·nt |  |  |  |  | ✓ | ✓ | ✗ | 6 |
| 7 | ADMINISTRATE_USERS | global | ✗ |  |  |  |  | ✓ | ✓ | ✗ | 4 |
| 8 | ADMINISTRATE_USERS | global | 403·nt |  |  |  |  | ✓ | ✓ | filt | 1 |
| 9 | ANNOTATE | project · object_set (set) | 403·nt | ✗ | ✗ | ✓ | ✓ | ✗ | ✓ |  | 10 |
| 10 | ANNOTATE | project | ✗ | ✗ | ✗ | ✓ | ✓ | ✗ | ✓ |  | 1 |
| 11 | EXPORT | projects (set) | 403·nt | ✗ ✗ ✓ | ✗ ✗ ✓ | ✓ | ✓ | ✗ ✗ ✓ | ✓ |  | 6 |
| 12 | EXPORT_FULL | projects (set) | 403·nt | ✗ ✗ ✓ | ✗ ✗ ✓ | ✗ ✗ ✓ | ✓ | ✗ ✗ ✓ | ✓ |  | 4 |
| 13 | READ | project · project (of the entity) · projects (set) | ✗ ✗ ✓ | ✗ ✓ ✓ | ✓ | ✓ | ✓ | ✗ ✓ ✓ | ✓ |  | 15 |
| 14 | READ | projects (set) · object_set (set) · project | 403·nt | ✗ ✓ ✓ | ✓ | ✓ | ✓ | ✗ ✓ ✓ | ✓ |  | 6 |
| 15 | READ | job | 403·nt |  |  |  |  |  | ✓ |  | 6 |
| 16 | READ | job | 403·nt |  |  |  |  | ✓ | ✓ | ✓ | 1 |
| 17 | none | none | ✓ |  |  |  |  | ✓ | ✓ | ✓ | 27 |
| 18 | require_user | none | 403·nt |  |  |  |  | ✓ | ✓ | ✓ | 29 |
| 19 | require_user | none | ✗ |  |  |  |  | ✓ | ✓ | ✓ | 3 |
| 20 | require_user | none | ✓ |  |  |  |  | ✓ | ✓ | ✓ | 2 |

### 3a. Sets of projects — mixed relations  (7 groups for 37 rows)

`mixed`: same access level, one project at Manage and one at none. `mixed-acc needed` / `short`: a PRIVATE project where the user holds exactly the privilege the action needs (or one level less) + an OPEN project with none. The whole call is refused if one project fails.

| # | action | resource | USER:mixed | USER:mixed-acc needed | USER:mixed-acc short | n entry points |
|---|---|---|---|---|---|---|
| 1 | ADMINISTRATE | projects (set) · projects (of the parents) (set) · object_set (set) | ✗ | ✗ | ✗ | 12 |
| 2 | ADMINISTRATE | projects (set) | 404 | 404 | 404 | 2 |
| 3 | ADMINISTRATE | projects (set) | filt | filt | filt | 2 |
| 4 | ANNOTATE | object_set (set) | ✗ | ✗ | ✗ | 2 |
| 5 | EXPORT | projects (set) | ✗ ✗ ✓ | ✓ | ✗ | 6 |
| 6 | EXPORT_FULL | projects (set) | ✗ ✗ ✓ | ✓ | ✗ | 4 |
| 7 | READ | projects (set) · object_set (set) | ✗ ✓ ✓ | ✓ | ✗ | 9 |

### 3b. Jobs — owner / other  (1 groups for 6 rows)

Relation of the caller to the job. `APP_ADMIN` bypasses it (see the main table).

| # | action | resource | USER:owner | USER:other | USERS_ADMIN:owner | USERS_ADMIN:other | n entry points |
|---|---|---|---|---|---|---|---|
| 1 | READ | job | ✓ | ✗ | ✓ | ✗ | 6 |

## 4. Subject × action × relation × resource × probe  (31 groups for 156 rows)

Each answer is marked with the probe outcome: no mark = probed and matching, `≠` known difference (probe got another answer, see PROBE_REPORT.md), `ᴾ` decided policy not in the code yet (strict xfail), `ˢ` skipped (mixed set on a single-project recipe), `ⁿ` not probed (no recipe: external service, auth flow…). Relation = privilege on one project; `USER` alone = no relation (resource is not a project or a job). Sets of projects and jobs have extra relations, in 4a / 4b. Entry points with the same answers in every column are one group.

| # | action | resource | entry points | ANONYMOUS | USER:none | USER:View | USER:Annotate | USER:Manage | USERS_ADMIN | APP_ADMIN | USER | n entry points |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | ADMINISTRATE | projects (set) · projects (of the parents) (set) · object_set (set) · project | `DarwinCoreExport` · `update_taxonomy_recast` · `update_acquisitions` · `create_collection` · `darwin_core_format_export` · `update_collection` · `erase_object_set` · `reset_object_set_to_predicted` · `revert_object_set_to_history` · `update_object_set` · `update_processes` · `create_project` (clone (on the source project)) · `erase_project` · `patch_project` · `project_merge` · `project_recompute_geography` · `project_recompute_sunpos` · `project_set_get_user_stats` · `update_project` · `update_samples` | 403·nt | ✗ | ✗ | ✗ | ✓ | ✗ | ✓ |  | 20 |
| 2 | ADMINISTRATE | project | `Subset` · `project_subset` | 403·ntⁿ | ✗ⁿ | ✗ⁿ | ✗ⁿ | ✓ⁿ | ✗ⁿ | ✓ⁿ |  | 2 |
| 3 | ADMINISTRATE | projects (set) | `erase_collection` · `get_collection` | 403·nt | 404 | 404 | 404 | ✓ | 404 | ✓ |  | 2 |
| 4 | ADMINISTRATE | projects (set) | `list_collections` · `search_collections` | 403·nt | filt | filt | filt | ✓ | filt | ✓ |  | 2 |
| 5 | ADMINISTRATE | projects (set) | `patch_collection` | 403·nt | ✗≠ | ✗≠ | ✗≠ | ✓≠ | ✗≠ | ✓ |  | 1 |
| 6 | ADMINISTRATE | project | `project_query` (when managing / updating) | ✗≠ | ✗ | ✗ | ✗ | ✓ | ✗ | ✓ |  | 1 |
| 7 | ADMINISTRATE_APP | global | `FilesCleanup` · `NightlyMaintenance` · `files_cleanup` · `nightly_maintenance` | 403·ntⁿ |  |  |  |  | ✗ⁿ | ✓ⁿ | ✗ⁿ | 4 |
| 8 | ADMINISTRATE_APP | global | `cleanup_images_1` · `digest_project_images` · `db_direct_query` | 403·nt |  |  |  |  | ✗ | ✓ | ✗ | 3 |
| 9 | ADMINISTRATE_USERS | global | `get_guest` · `get_guests` · `search_guest` | 403·nt |  |  |  |  | ✓ | ✓ | ✗≠ | 3 |
| 10 | ADMINISTRATE_USERS | global | `update_guest` · `update_organization` · `update_user` | 403·nt |  |  |  |  | ✓ | ✓ | ✗ | 3 |
| 11 | ADMINISTRATE_USERS | global | `create_guest` · `get_organizations` | ✗ |  |  |  |  | ✓ | ✓ | ✗≠ | 2 |
| 12 | ADMINISTRATE_USERS | global | `activate_user` · `create_user` | ✗≠ |  |  |  |  | ✓ | ✓ | ✗ | 2 |
| 13 | ADMINISTRATE_USERS | global | `get_users` | 403·nt |  |  |  |  | ✓ | ✓ | filt | 1 |
| 14 | ANNOTATE | project · object_set (set) | `FileImport` · `Prediction` · `SimpleImport` · `classify_auto_mult_object_set` · `classify_object_set` · `predict_object_set` · `reclassify_object_set` · `import_file` · `set_project_predict_settings` · `simple_import` | 403·nt | ✗ | ✗ | ✓ | ✓ | ✗ | ✓ |  | 10 |
| 15 | ANNOTATE | project | `get_object_set_similarity_search` | ✗ | ✗ | ✗ | ✓ | ✓ | ✗ | ✓ |  | 1 |
| 16 | EXPORT | projects (set) | `GenExport` · `GeneralExport` (without images) · `SummaryExport` · `export_object_set` · `export_object_set_general` (without images) · `export_object_set_summary` | 403·nt | ✗ ✗ ✓ | ✗ ✗ ✓ | ✓ | ✓ | ✗ ✗ ✓ | ✓ |  | 6 |
| 17 | EXPORT_FULL | projects (set) | `BackupExport` · `GeneralExport` (with images) · `export_object_set_backup` · `export_object_set_general` (with images) | 403·nt | ✗ ✗ ✓ | ✗ ✗ ✓ | ✗ ✗ ✓ | ✓ | ✗ ✗ ✓ | ✓ |  | 4 |
| 18 | READ | project · project (of the entity) · projects (set) | `reclassif_project_stats` · `acquisition_query` · `acquisitions_search` · `object_query` · `object_query_history` · `get_object_set_summary` · `process_query` · `project_collections` · `project_query` (default) · `project_set_get_stats` · `sample_query` · `sample_set_get_stats` · `samples_search` | ✗ ✗ ✓ | ✗ ✓ ✓ | ✓ | ✓ | ✓ | ✗ ✓ ✓ | ✓ |  | 13 |
| 19 | READ | projects (set) · object_set (set) · project | `get_taxonomy_recast` · `object_set_predictions` · `query_object_set_parents` · `project_check` · `project_set_get_column_stats` · `project_stats` | 403·nt | ✗ ✓ ✓ | ✓ | ✓ | ✓ | ✗ ✓ ✓ | ✓ |  | 6 |
| 20 | READ | job | `erase_job` · `get_job` · `get_job_file` · `get_job_log_file` · `reply_job_question` · `restart_job` | 403·nt |  |  |  |  |  | ✓ |  | 6 |
| 21 | READ | job | `list_jobs` | 403·nt |  |  |  |  | ✓ | ✓ | ✓ | 1 |
| 22 | READ | project | `get_object_set` | ✗ ✗ ✓ᴾ | ✗ ✓ ✓ | ✓ | ✓ | ✓ | ✗ ✓ ✓ | ✓ |  | 1 |
| 23 | READ | projects (set) | `samples_search_post` | ✗ⁿ ✗ⁿ ✓ⁿ | ✗ⁿ ✓ⁿ ✓ⁿ | ✓ⁿ | ✓ⁿ | ✓ⁿ | ✗ⁿ ✓ⁿ ✓ⁿ | ✓ⁿ |  | 1 |
| 24 | none | none | `query_root_taxa` · `query_taxa` · `query_taxa_set` · `query_taxa_usage` · `search_taxa` · `system_status` · `collection_by_title` · `instrument_cnn_networks` · `instrument_query` · `get_migrated_ids` · `query_ml_models` · `used_constants` · `search_organizations` · `get_users_admins` | ✓ |  |  |  |  | ✓ | ✓ | ✓ | 14 |
| 25 | none | none | `openid_callback` · `openid_login` · `openid_logout` · `query_taxa_in_worms` · `search_worms_name` · `wormsification_taxa_set` · `login` · `refresh_token` · `revoke_token` · `token` · `collection_by_short_title` · `get_image` · `reset_user_password` | ✓ⁿ |  |  |  |  | ✓ⁿ | ✓ⁿ | ✓ⁿ | 13 |
| 26 | require_user | none | `list_common_files` · `activity_monitor` · `create_user_file` · `list_user_files` · `move_user_file` · `post_user_file` · `remove_user_file` · `reclassif_stats` · `search_taxonomy_recast` · `taxa_tree_status` · `collection_aggregated_projects_properties` · `do_nothing` · `system_error` · `create_project` (create) · `project_dump` · `get_admin_users` · `get_current_user_prefs` · `get_user` · `search_user` · `set_current_user_prefs` · `show_current_user` | 403·nt |  |  |  |  | ✓ | ✓ | ✓ | 21 |
| 27 | require_user | none | `get_unpack_status` · `add_taxon_in_central` · `get_taxon_in_central` · `get_taxonomy_worms` · `pull_taxa_update_from_central` · `push_taxa_stats_in_central` · `user_files_upload` | 403·ntⁿ |  |  |  |  | ✓ⁿ | ✓ⁿ | ✓ⁿ | 7 |
| 28 | require_user | none | `add_worms_taxon` · `search_edmo_organizations` | ✗ⁿ |  |  |  |  | ✓ⁿ | ✓ⁿ | ✓ⁿ | 2 |
| 29 | require_user | none | `list_projects` · `search_projects` | ✓ᴾ |  |  |  |  | ✓ | ✓ | ✓ | 2 |
| 30 | require_user | none | `classify_auto_object_set` | 403·nt |  |  |  |  | ✓≠ | ✓ | ✓≠ | 1 |
| 31 | require_user | none | `create_organization` | ✗ |  |  |  |  | ✓ | ✓ | ✓ | 1 |

### 4a. Sets of projects — mixed relations  (11 groups for 37 rows)

`mixed`: same access level, one project at Manage and one at none. `mixed-acc needed` / `short`: a PRIVATE project where the user holds exactly the privilege the action needs (or one level less) + an OPEN project with none. The whole call is refused if one project fails.

| # | action | resource | entry points | USER:mixed | USER:mixed-acc needed | USER:mixed-acc short | n entry points |
|---|---|---|---|---|---|---|---|
| 1 | ADMINISTRATE | projects (set) | `DarwinCoreExport` · `update_taxonomy_recast` · `create_collection` · `darwin_core_format_export` · `update_collection` · `project_set_get_user_stats` | ✗ | ✗ | ✗ | 6 |
| 2 | ADMINISTRATE | projects (of the parents) (set) · object_set (set) | `update_acquisitions` · `erase_object_set` · `update_object_set` · `update_processes` · `update_samples` | ✗ˢ | ✗ˢ | ✗ˢ | 5 |
| 3 | ADMINISTRATE | projects (set) | `erase_collection` · `get_collection` | 404 | 404 | 404 | 2 |
| 4 | ADMINISTRATE | projects (set) | `list_collections` · `search_collections` | filt | filt | filt | 2 |
| 5 | ADMINISTRATE | projects (set) | `patch_collection` | ✗≠ | ✗≠ | ✗≠ | 1 |
| 6 | ANNOTATE | object_set (set) | `classify_auto_mult_object_set` · `classify_object_set` | ✗ˢ | ✗ˢ | ✗ˢ | 2 |
| 7 | EXPORT | projects (set) | `GenExport` · `GeneralExport` (without images) · `SummaryExport` · `export_object_set` · `export_object_set_general` (without images) · `export_object_set_summary` | ✗ ✗ ✓ | ✓ | ✗ | 6 |
| 8 | EXPORT_FULL | projects (set) | `BackupExport` · `GeneralExport` (with images) · `export_object_set_backup` · `export_object_set_general` (with images) | ✗ ✗ ✓ | ✓ | ✗ | 4 |
| 9 | READ | projects (set) | `get_taxonomy_recast` · `project_set_get_column_stats` · `project_set_get_stats` · `sample_set_get_stats` · `samples_search` | ✗ ✓ ✓ | ✓ | ✗ | 5 |
| 10 | READ | projects (set) · object_set (set) | `acquisitions_search` · `object_set_predictions` · `query_object_set_parents` | ✗ˢ ✓ˢ ✓ˢ | ✓ˢ | ✗ˢ | 3 |
| 11 | READ | projects (set) | `samples_search_post` | ✗ⁿ ✓ⁿ ✓ⁿ | ✓ⁿ | ✗ⁿ | 1 |

### 4b. Jobs — owner / other  (1 groups for 6 rows)

Relation of the caller to the job. `APP_ADMIN` bypasses it (see the main table).

| # | action | resource | entry points | USER:owner | USER:other | USERS_ADMIN:owner | USERS_ADMIN:other | n entry points |
|---|---|---|---|---|---|---|---|---|
| 1 | READ | job | `erase_job` · `get_job` · `get_job_file` · `get_job_log_file` · `reply_job_question` · `restart_job` | ✓ | ✗ | ✓ | ✗ | 6 |

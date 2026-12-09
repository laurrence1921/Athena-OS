from django.urls import path

from . import (
    access_views,
    autolabel_views,
    conflict_views,
    junction_context_views as jc_views,
    dataset_views,
    detector_discovery_views,
    example_views,
    execution_views,
    feed_views,
    incident_views,
    feedback_views,
    inference_pages,
    inference_views,
    junction_views,
    live_rtsp_views,
    operation_preflight,
    operation_views,
    recording_views,
    results_views,
    road_views,
    settings_views,
    source_recording_views,
    training_views,
    views,
    vision_pages,
    vision_views,
)

urlpatterns = [
    path("", junction_views.home, name="home"),
    path("detectors/discover", detector_discovery_views.detector_discovery_page, name="detector-discovery"),
    path("api/detector-discovery/catalog", detector_discovery_views.detector_discovery_catalog, name="detector-discovery-catalog"),
    path("api/detector-discovery/drafts", detector_discovery_views.detector_discovery_drafts, name="detector-discovery-drafts"),
    path("api/detector-discovery/drafts/<uuid:draft_id>", detector_discovery_views.detector_discovery_draft, name="detector-discovery-draft"),
    path("detectors", views.dashboard, name="dashboard"),
    path("operations", vision_pages.operations_page, name="operations-page"),
    path("junction", junction_views.junction_page, name="junction-page"),
    path("junction/pitch", junction_views.junction_pitch, name="junction-pitch"),
    path("junction/simulation", junction_views.junction_simulation, name="junction-simulation"),
    path("junction/incidents", incident_views.incidents_page, name="junction-incidents"),
    path("junction/recorded", road_views.junction_recorded_page, name="junction-recorded"),
    path("junction/feeds", feed_views.feeds_page, name="junction-feeds"),
    path("junction/feeds/media/<path:media_path>", feed_views.feed_media, name="junction-feed-media"),
    path("api/junction/layouts", road_views.road_layouts, name="junction-layouts"),
    path("api/junction/layouts/<uuid:layout_id>", road_views.road_layout_detail, name="junction-layout"),
    path("api/junction/calibrations", road_views.calibrations, name="junction-calibrations"),
    path(
        "api/junction/calibrations/<uuid:calibration_id>", road_views.calibration_detail, name="junction-calibration"
    ),
    path("api/junction/alignments", road_views.alignments, name="junction-alignments"),
    path("api/junction/mappings", road_views.mappings, name="junction-mappings"),
    path("api/junction/mappings/<uuid:mapped_set_id>", road_views.mapping_detail, name="junction-mapping"),
    path("api/junction/conflict-analyses", conflict_views.conflict_analyses, name="junction-conflict-analyses"),
    path(
        "api/junction/conflict-analyses/<uuid:analysis_id>",
        conflict_views.conflict_analysis_detail,
        name="junction-conflict-analysis",
    ),
    path(
        "api/junction/conflict-analyses/<uuid:analysis_id>/at",
        conflict_views.conflict_analysis_at,
        name="junction-conflict-analysis-at",
    ),
    path("api/junction/lane-geometries", jc_views.lane_geometries, name="junction-lane-geometries"),
    path("api/junction/configurations", jc_views.configurations, name="junction-configurations"),
    path("api/junction/queue-analyses", jc_views.queue_analyses, name="junction-queue-analyses"),
    path("api/junction/queue-analyses/<uuid:analysis_id>", jc_views.queue_analysis_detail, name="junction-queue-analysis"),
    path("api/junction/queue-analyses/<uuid:analysis_id>/at", jc_views.queue_analysis_at, name="junction-queue-analysis-at"),
    path("api/junction/forecast-analyses", jc_views.forecast_analyses, name="junction-forecast-analyses"),
    path(
        "api/junction/forecast-analyses/<uuid:analysis_id>", jc_views.forecast_analysis_detail, name="junction-forecast-analysis"
    ),
    path(
        "api/junction/forecast-analyses/<uuid:analysis_id>/at",
        jc_views.forecast_analysis_at,
        name="junction-forecast-analysis-at",
    ),
    path("api/junction/match-sets", road_views.match_sets, name="junction-match-sets"),
    path("api/junction/match-sets/<uuid:match_set_id>", road_views.match_set_detail, name="junction-match-set"),
    path(
        "api/junction/match-sets/<uuid:match_set_id>/snapshot",
        road_views.match_set_snapshot,
        name="junction-match-set-snapshot",
    ),
    path(
        "api/junction/match-sets/<uuid:match_set_id>/timeline",
        road_views.match_set_timeline,
        name="junction-match-set-timeline",
    ),
    path("api/access-incidents", incident_views.access_incidents, name="access-incidents"),
    path("api/access-incidents/<uuid:incident_id>", incident_views.access_incident_detail, name="access-incident"),
    path(
        "api/access-incidents/<uuid:incident_id>/actions",
        incident_views.access_incident_actions,
        name="access-incident-actions",
    ),
    path(
        "api/access-incidents/<uuid:incident_id>/reproduce",
        incident_views.access_incident_reproduce,
        name="access-incident-reproduce",
    ),
    path(
        "api/access-incidents/<uuid:incident_id>/recommendations",
        jc_views.incident_recommendations,
        name="access-incident-recommendations",
    ),
    path(
        "api/access-incidents/<uuid:incident_id>/recommendations/<uuid:recommendation_id>/decision",
        jc_views.recommendation_decision,
        name="access-incident-recommendation-decision",
    ),
    path("api/access-incidents/<uuid:incident_id>/verify", jc_views.incident_verify, name="access-incident-verify"),
    path("inspect/new", vision_pages.inspect_new, name="inspect-new"),
    path("inspections", vision_pages.inspections_page, name="inspections-page"),
    path("inspections/<uuid:inspection_id>", vision_pages.inspection_report, name="inspection-report"),
    path("settings/ai", vision_pages.ai_settings_page, name="ai-settings"),
    path("docs", vision_pages.docs_page, name="docs-page"),
    path("robots.txt", vision_pages.robots_txt, name="robots-txt"),
    path("sitemap.xml", vision_pages.sitemap_xml, name="sitemap-xml"),
    path("api/vision/templates", vision_views.vision_templates, name="vision-templates"),
    path("api/vision/connection", vision_views.vision_connection, name="vision-connection"),
    path("api/vision/connection/test", vision_views.vision_connection_test, name="vision-connection-test"),
    path("api/vision/status", vision_views.vision_status, name="vision-status"),
    path("api/operation-drafts", operation_views.operation_drafts, name="operation-drafts"),
    path("api/operation-drafts/<uuid:draft_id>", operation_views.operation_draft, name="operation-draft"),
    path("api/operation-preflight", operation_preflight.operation_preflight, name="operation-preflight"),
    path(
        "api/operation-drafts/<uuid:draft_id>/versions",
        operation_views.operation_draft_versions,
        name="operation-draft-versions",
    ),
    # Named single-purpose bay actions (T17): duplicate mints a fresh stable ID,
    # rename keeps the ID. A plain draft save carries corner edits and add/remove.
    path(
        "api/operation-drafts/<uuid:draft_id>/bays/actions",
        operation_views.operation_draft_bay_actions,
        name="operation-draft-bay-actions",
    ),
    path("api/operation-sites", operation_views.operation_sites, name="operation-sites"),
    path("api/operation-sources", operation_views.operation_sources, name="operation-sources"),
    path(
        "api/operation-sources/<uuid:source_id>/credential",
        operation_views.source_credential,
        name="source-credential",
    ),
    path(
        "api/operation-sources/<uuid:source_id>/live-rtsp/preview",
        live_rtsp_views.source_live_rtsp_preview,
        name="source-live-rtsp-preview",
    ),
    path(
        "api/live-rtsp/support",
        live_rtsp_views.live_rtsp_support,
        name="live-rtsp-support",
    ),
    path(
        "api/approved-destinations",
        operation_views.approved_destinations,
        name="approved-destinations",
    ),
    path(
        "api/operation-sources/<uuid:source_id>/recordings",
        source_recording_views.source_recordings,
        name="source-recordings",
    ),
    path(
        "api/operation-sources/<uuid:source_id>/recordings/<uuid:recording_id>/content",
        source_recording_views.source_recording_content,
        name="source-recording-content",
    ),
    # The user-entered object-size estimate for one source's view (T12); the
    # guidance text is served with it so the UI's words cannot drift.
    path(
        "api/operation-sources/<uuid:source_id>/view-estimate",
        source_recording_views.source_view_estimate,
        name="source-view-estimate",
    ),
    path("api/operations", operation_views.operations, name="operations"),
    path("api/operations/<uuid:operation_id>", operation_views.operation_detail, name="operation-detail"),
    path(
        "api/operations/<uuid:operation_id>/source-views",
        operation_views.operation_source_views,
        name="operation-source-views",
    ),
    path(
        "api/operations/<uuid:operation_id>/geometry-versions",
        operation_views.operation_geometry_versions,
        name="operation-geometry-versions",
    ),
    path(
        "api/operations/<uuid:operation_id>/recipe-versions",
        operation_views.operation_recipe_versions,
        name="operation-recipe-versions",
    ),
    path(
        "api/operations/<uuid:operation_id>/policy-versions",
        operation_views.operation_policy_versions,
        name="operation-policy-versions",
    ),
    path(
        "api/operations/<uuid:operation_id>/model-bindings",
        operation_views.operation_model_bindings,
        name="operation-model-bindings",
    ),
    path(
        "api/operations/<uuid:operation_id>/screen-versions",
        operation_views.operation_screen_versions,
        name="operation-screen-versions",
    ),
    path(
        "api/operations/<uuid:operation_id>/board-preview",
        operation_views.operation_board_preview,
        name="operation-board-preview",
    ),
    path(
        "api/operation-drafts/<uuid:draft_id>/release-bundles",
        operation_views.operation_release_bundles,
        name="operation-release-bundles",
    ),
    path(
        "api/operation-release-bundles/<uuid:bundle_id>/executions",
        execution_views.bundle_executions,
        name="operation-bundle-executions",
    ),
    path(
        "api/operation-executions/<uuid:execution_id>",
        execution_views.execution_detail,
        name="operation-execution-detail",
    ),
    path(
        "api/operation-executions/<uuid:execution_id>/cancel",
        execution_views.execution_cancel,
        name="operation-execution-cancel",
    ),
    path(
        "api/operation-executions/<uuid:execution_id>/learning-examples/capture",
        example_views.execution_capture_examples,
        name="operation-execution-capture-examples",
    ),
    path(
        "api/operations/<uuid:operation_id>/learning-examples",
        example_views.operation_learning_examples,
        name="operation-learning-examples",
    ),
    path(
        "api/operations/<uuid:operation_id>/training-frames",
        example_views.operation_training_frames,
        name="operation-training-frames",
    ),
    path(
        "api/operation-training-frames/<uuid:frame_id>/annotations",
        example_views.operation_training_frame_annotations,
        name="operation-training-frame-annotations",
    ),
    path(
        "api/operation-training-frames/<uuid:frame_id>/review",
        example_views.operation_training_frame_review,
        name="operation-training-frame-review",
    ),
    path(
        "api/operation-training-frames/<uuid:frame_id>/image",
        example_views.operation_training_frame_image,
        name="operation-training-frame-image",
    ),
    path(
        "api/operation-learning-examples/<uuid:example_id>/status",
        example_views.learning_example_status,
        name="operation-learning-example-status",
    ),
    path(
        "api/operations/<uuid:operation_id>/review-queue",
        example_views.operation_review_queue,
        name="operation-review-queue",
    ),
    path(
        "api/operations/<uuid:operation_id>/review-queue/bulk",
        example_views.operation_review_queue_bulk,
        name="operation-review-queue-bulk",
    ),
    path(
        "api/operations/<uuid:operation_id>/learning-splits",
        example_views.operation_learning_splits,
        name="operation-learning-splits",
    ),
    path(
        "api/operations/<uuid:operation_id>/teaching",
        example_views.operation_teaching_overview,
        name="operation-teaching-overview",
    ),
    path(
        "api/operations/<uuid:operation_id>/teaching-jobs",
        example_views.operation_teaching_jobs,
        name="operation-teaching-jobs",
    ),
    path(
        "api/operation-teaching-jobs/<uuid:job_id>",
        example_views.operation_teaching_job_detail,
        name="operation-teaching-job-detail",
    ),
    path(
        "api/operation-teaching-jobs/<uuid:job_id>/cancel",
        example_views.operation_teaching_job_cancel,
        name="operation-teaching-job-cancel",
    ),
    path(
        "api/operation-teaching-jobs/<uuid:job_id>/retry",
        example_views.operation_teaching_job_retry,
        name="operation-teaching-job-retry",
    ),
    path(
        "api/operation-drafts/<uuid:draft_id>/recording",
        recording_views.operation_recording,
        name="operation-recording",
    ),
    path(
        "api/operation-drafts/<uuid:draft_id>/recording/content",
        recording_views.operation_recording_content,
        name="operation-recording-content",
    ),
    path("api/inspections", vision_views.inspection_collection, name="inspection-list"),
    path("api/inspections/summary", vision_views.inspection_summary, name="inspection-summary"),
    path("api/inspections/<uuid:inspection_id>", vision_views.inspection_detail, name="inspection-detail"),
    path("api/inspections/<uuid:inspection_id>/rerun", vision_views.inspection_rerun, name="inspection-rerun"),
    path("api/inspections/<uuid:inspection_id>/feedback", vision_views.inspection_feedback, name="inspection-feedback"),
    path(
        "api/inspections/<uuid:inspection_id>/images/<int:position>",
        vision_views.inspection_image,
        name="inspection-image",
    ),
    path("api/me", views.api_me, name="me"),
    path("api/version", views.api_version, name="version"),
    # What Athena can be asked to learn (the task-recipe registry; any signed-in role can read)
    path("api/recipes", views.api_recipes, name="recipes"),
    # Who holds which role (administrators only): the screen, the people, and the record of changes
    path("access", access_views.access_page, name="access-page"),
    path("api/access", access_views.access_overview, name="access-overview"),
    path("api/access/changes", access_views.access_changes, name="access-changes"),
    path("api/access/people/<int:user_id>/console", access_views.access_console_role, name="access-console-role"),
    path("api/access/people/<int:user_id>/projects", access_views.access_project_role, name="access-project-role"),
    # Whether the teaching helper may download ready-made models (administrators change it; Trainers can read it)
    path("api/console/training-downloads", settings_views.training_downloads, name="console-training-downloads"),
    path("api/projects", views.project_collection, name="project-list-create"),
    path("api/projects/<uuid:project_id>", views.project_detail, name="project-detail"),
    path("api/projects/<uuid:project_id>/assets", views.project_assets, name="project-assets"),
    path(
        "api/projects/<uuid:project_id>/assets/<uuid:asset_id>",
        views.project_asset_detail,
        name="project-asset-detail",
    ),
    path(
        "api/projects/<uuid:project_id>/assets/<uuid:asset_id>/negative",
        views.project_asset_negative,
        name="project-asset-negative",
    ),
    path(
        "api/projects/<uuid:project_id>/assets/<uuid:asset_id>/content",
        views.project_asset_content,
        name="project-asset-content",
    ),
    path(
        "api/projects/<uuid:project_id>/assets/<uuid:asset_id>/annotations",
        views.project_asset_annotations,
        name="project-asset-annotations",
    ),
    path(
        "api/projects/<uuid:project_id>/assets/<uuid:asset_id>/annotations/<uuid:annotation_id>",
        views.box_annotation_detail,
        name="box-annotation-detail",
    ),
    # The non-image twin: generic AssetAnnotation detail (image projects keep box-annotation-detail)
    path(
        "api/projects/<uuid:project_id>/asset-annotations/<uuid:annotation_id>",
        views.asset_annotation_detail,
        name="asset-annotation-detail",
    ),
    path("api/autolabel", autolabel_views.autolabel_status, name="autolabel-status"),
    path(
        "api/projects/<uuid:project_id>/autolabel",
        autolabel_views.project_autolabel,
        name="project-autolabel",
    ),
    path(
        "api/projects/<uuid:project_id>/autolabel/<uuid:job_id>/cancel",
        autolabel_views.project_autolabel_cancel,
        name="project-autolabel-cancel",
    ),
    path(
        "api/projects/<uuid:project_id>/annotations/review",
        autolabel_views.project_annotation_review,
        name="project-annotation-review",
    ),
    path(
        "api/projects/<uuid:project_id>/datasets",
        dataset_views.project_datasets,
        name="project-datasets",
    ),
    path(
        "api/projects/<uuid:project_id>/datasets/readiness",
        dataset_views.project_dataset_readiness,
        name="project-dataset-readiness",
    ),
    # Document-fields only. Versions stay on project-datasets; this route does not store a result.
    path(
        "api/projects/<uuid:project_id>/datasets/compare",
        dataset_views.project_dataset_compare,
        name="project-dataset-compare",
    ),
    path(
        "api/projects/<uuid:project_id>/datasets/<uuid:dataset_id>",
        dataset_views.project_dataset_detail,
        name="project-dataset-detail",
    ),
    path(  # trailing-slash alias
        "api/projects/<uuid:project_id>/datasets/<uuid:dataset_id>/",
        dataset_views.project_dataset_detail,
    ),
    path(
        "api/projects/<uuid:project_id>/datasets/<uuid:dataset_id>/export",
        dataset_views.project_dataset_export,
        name="project-dataset-export",
    ),
    path(
        "api/projects/<uuid:project_id>/datasets/<uuid:dataset_id>/exports",
        dataset_views.project_dataset_exports,
        name="project-dataset-exports",
    ),
    # Training runs, model versions and staged approval
    path(
        "api/projects/<uuid:project_id>/training/backends", training_views.training_backends, name="training-backends"
    ),
    path(
        "api/projects/<uuid:project_id>/training/readiness",
        training_views.training_readiness,
        name="training-readiness",
    ),
    path("api/projects/<uuid:project_id>/training/runs", training_views.training_runs, name="training-runs"),
    path(
        "api/projects/<uuid:project_id>/training/runs/<uuid:run_id>",
        training_views.training_run_detail,
        name="training-run-detail",
    ),
    path(
        "api/projects/<uuid:project_id>/training/runs/<uuid:run_id>/cancel",
        training_views.training_run_cancel,
        name="training-run-cancel",
    ),
    path("api/projects/<uuid:project_id>/models", training_views.model_collection, name="model-list"),
    path("api/projects/<uuid:project_id>/models/<uuid:model_id>", training_views.model_detail, name="model-detail"),
    path(
        "api/projects/<uuid:project_id>/models/<uuid:model_id>/evaluation",
        training_views.model_evaluation,
        name="model-evaluation",
    ),
    path("api/projects/<uuid:project_id>/models/<uuid:model_id>/stage", training_views.model_stage, name="model-stage"),
    path(
        "api/projects/<uuid:project_id>/models/<uuid:model_id>/approve",
        training_views.model_approve,
        name="model-approve",
    ),
    path(
        "api/projects/<uuid:project_id>/models/<uuid:model_id>/rollback",
        training_views.model_rollback,
        name="model-rollback",
    ),
    # Inference apps, observations and feedback
    path("api/projects/<uuid:project_id>/inference/apps", inference_views.inference_apps, name="inference-apps"),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>",
        inference_views.inference_app_detail,
        name="inference-app-detail",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/preview",
        inference_views.inference_app_preview,
        name="inference-app-preview",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/run",
        inference_views.inference_app_run,
        name="inference-app-run",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/observations",
        inference_views.inference_observations,
        name="inference-observations",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/observations/<uuid:observation_id>",
        inference_views.inference_observation_detail,
        name="inference-observation-detail",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/observations/<uuid:observation_id>/image",
        inference_views.inference_observation_image,
        name="inference-observation-image",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/observations/<uuid:observation_id>/feedback",
        inference_views.inference_observation_feedback,
        name="inference-observation-feedback",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/observations/<uuid:observation_id>/decision",
        inference_views.inference_observation_decision,
        name="inference-observation-decision",
    ),
    path(
        "api/projects/<uuid:project_id>/inference/apps/<uuid:app_id>/feedback/export",
        inference_views.inference_feedback_export,
        name="inference-feedback-export",
    ),
    # Pages: the builder ("Set up your check screen") and the operator's check screen
    path(
        "projects/<uuid:project_id>/check-screen/setup",
        inference_pages.checkscreen_setup,
        name="checkscreen-setup",
    ),
    path("check/<slug:slug>", inference_pages.checkscreen_operator, name="checkscreen-operator"),
    # Operator feedback pulled into the project as reviewable pictures (Needs-review boxes only)
    path(
        "api/projects/<uuid:project_id>/feedback/corrections",
        feedback_views.feedback_corrections,
        name="feedback-corrections",
    ),
    path(
        "api/projects/<uuid:project_id>/feedback/corrections/import",
        feedback_views.feedback_corrections_import,
        name="feedback-corrections-import",
    ),
    path(
        "api/projects/<uuid:project_id>/datasets/health",
        dataset_views.project_dataset_health,
        name="project-dataset-health",
    ),
    path(
        "api/projects/<uuid:project_id>/models/<uuid:model_id>/results/plain",
        results_views.model_results_plain,
        name="model-results-plain",
    ),
]

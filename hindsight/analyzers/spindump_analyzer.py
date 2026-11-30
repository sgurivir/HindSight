#!/usr/bin/env python3
# Created by Sridhar Gurivireddy
"""
Main entry point for Spindump Analysis.

Reads a macOS/iOS spindump text file, selects the processes named in the JSON
config's `processes` list, and sends each of their thread callstacks to the LLM
to look for speed / performance improvement opportunities.

Mirrors `trace_analyzer` end to end — JSON config → async multi-stage LLM
pipeline with tools → knowledge store read/write → publisher/subscriber
results → directory-organized HTML report — with two deliberate differences:

  * **No AST generation.** Code navigation is done entirely by the LLM through
    the existing tools plus the knowledge store. What replaces AST is the repo
    file index (`FileContentProvider.from_repo`), a name→paths map built by one
    `rglob` walk. That index is what makes deterministic frame→repo-file
    narrowing possible, and it is required.
  * **No LLM-based filename extraction.** A spindump contains no filenames at
    all (measured: 0 of 23846 frames), so `FileNameExtractorFromTrace` would
    return `[]` for every thread. `FrameFileResolver` extracts type names from
    symbols and resolves them against the file index instead — deterministic,
    no LLM call.

Finding nothing on a given callstack is an expected, non-error outcome.
"""

import argparse
import asyncio
import os
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .analysis_runner import AnalysisRunner
from .analysis_runner_mixins import ReportGeneratorMixin, UnifiedIssueFilterMixin
from .base_analyzer import BaseAnalyzer
from .directory_classifier import DirectoryClassifier
from .token_tracker import TokenTracker
from ..core.constants import (
    SPINDUMP_ANALYZER_DEFAULT_THREADS,
    SPINDUMP_ANALYZER_DEFAULT_WORKERS,
)
from ..core.errors import AnalyzerErrorCode
from ..core.spindump_util import (
    FrameFileResolver,
    SpindumpPromptBuilder,
    filter_idle_threads,
    parse_spindump,
)
from ..orchestration import (
    AnalysisContext,
    AnalysisSession,
    SpindumpPipeline,
    SpindumpRunSummary,
    SpindumpWork,
)
from ..progress_util.analyzed_records_registry import AnalyzedRecordsRegistry
from ..report.enhanced_report_generator import (
    calculate_stats,
    generate_html_report_with_callstacks,
)
from ..utils.config_util import (
    ConfigValidationError,
    get_api_key_from_config,
    get_llm_provider_type,
    load_config_tolerant,
)
from ..utils.issue_organizer_util import organize_issues_complete
from ..utils.log_util import setup_default_logging
from ..utils.output_directory_provider import get_output_directory_provider

project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

from results_store.spindump_analysys_results_local_fs_subscriber import (  # noqa: E402
    SpindumpAnalysysResultsLocalFSSubscriber,
)
from results_store.trace_analysis_publisher import (  # noqa: E402
    TraceAnalysisResultsPublisher,
)

# Results, prompts, and reports all live under this name.
SPINDUMP_ANALYSIS_DIR = "spindump_analysis"

DEFAULT_PROJECT_NAME = "Spindump Analysis"


class SpindumpAnalyzer(BaseAnalyzer):
    """Analyzer that performs LLM-based spindump thread analysis."""

    def __init__(self):
        super().__init__()
        self.config = None
        self.api_key = None
        self.repo_path = None

    def name(self) -> str:
        return "SpindumpAnalyzer"

    def initialize(self, config: Mapping[str, Any]) -> None:
        """Setup and prepare for spindump analysis."""
        super().initialize(config)
        self.config = dict(config)
        self.api_key = config.get("api_key")
        self.repo_path = config.get("repo_path")

    def analyze_function(self, func_record: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        """Single-function entry point — not applicable to spindump analysis.

        Retained for `BaseAnalyzer` interface compatibility. The work unit here
        is a whole thread, not a function; drive `SpindumpAnalysisRunner`.
        """
        raise NotImplementedError(
            "SpindumpAnalyzer.analyze_function is not supported; use "
            "SpindumpAnalysisRunner._run_spindump_analysis (thread-oriented pipeline)."
        )

    def finalize(self) -> None:
        """Cleanup after analysis."""
        pass


class SpindumpAnalysisRunner(UnifiedIssueFilterMixin, ReportGeneratorMixin, AnalysisRunner):
    """Main runner class for spindump analysis with LLM.

    Uses UnifiedIssueFilterMixin for shared issue filter initialization and
    ReportGeneratorMixin for shared report generation helpers.
    """

    def __init__(self):
        super().__init__()

        self.analyzed_records_registry = None
        self._registry_lock = threading.Lock()  # Protects analyzed_records_registry
        self._token_tracker_lock = threading.Lock()  # Protects token_tracker

        self.api_key = None
        self.config = None
        self.repo_path = None
        self.num_threads_to_analyze = None
        self.process_overrides: Optional[List[str]] = None
        self.skip_idle_override: Optional[bool] = None

        self.unified_issue_filter = None

        # Cross-thread tallies so a "zero improvements" run can always say
        # whether the LLM found nothing or the filters dropped everything.
        # `_publish_result_sync` runs on worker threads, hence the lock.
        self._filter_counts_lock = threading.Lock()
        self._issues_reported_by_llm = 0
        self._issues_dropped_by_filter = 0

        self._subscribers = []

    # ------------------------------------------------------------------
    # Subscribers / publisher
    # ------------------------------------------------------------------

    def add_results_subscriber(self, subscriber) -> None:
        """Register a subscriber to receive spindump analysis results.

        Must be called before `run()`.
        """
        self._subscribers.append(subscriber)
        self.logger.info(f"Added subscriber: {type(subscriber).__name__}")

    def _initialize_publisher_subscriber(self) -> None:
        """Initialize the publisher-subscriber system for spindump results.

        The trace publisher's shape already fits — one analysis unit, one
        callstack, one result dict — so it is reused verbatim; only the on-disk
        subscriber differs.
        """
        try:
            self.results_publisher = TraceAnalysisResultsPublisher()
            self.logger.info("Initialized TraceAnalysisResultsPublisher for spindump results")

            for subscriber in self._subscribers:
                self.results_publisher.subscribe(subscriber)
                self.logger.info(f"Subscribed {type(subscriber).__name__} to publisher")

            repo_name = os.path.basename(self.repo_path.rstrip("/"))
            for subscriber in self._subscribers:
                if hasattr(subscriber, "load_existing_results"):
                    loaded = subscriber.load_existing_results(repo_name, self.results_publisher)
                    if loaded > 0:
                        self.logger.info(
                            f"Loaded {loaded} existing spindump analysis results for caching "
                            f"via {type(subscriber).__name__}"
                        )
        except Exception as e:
            self.logger.error(f"Failed to initialize publisher-subscriber system: {e}")
            raise RuntimeError(f"Publisher-subscriber system initialization failed: {e}")

    # ------------------------------------------------------------------
    # Directory analysis (shared with trace_analyzer's approach)
    # ------------------------------------------------------------------

    def _enhance_config_with_directory_analysis(self, config: dict) -> None:
        """Merge static (and, when an API key is present, LLM-suggested)
        directory exclusions into the config.
        """
        try:
            static_exclusions = DirectoryClassifier.get_recommended_exclude_directories_safe(
                self.repo_path,
                user_provided_include_list=config.get("include_directories"),
                user_provided_exclude_list=config.get("exclude_directories"),
            )
            if static_exclusions:
                existing = config.get("exclude_directories", [])
                if isinstance(existing, list):
                    config["exclude_directories"] = list(set(existing + static_exclusions))
                else:
                    config["exclude_directories"] = static_exclusions
                self.logger.info(
                    f"Enhanced exclude_directories with {len(static_exclusions)} "
                    "recommended exclusions"
                )

            api_key = config.get("api_key") or self.api_key
            if not api_key:
                self.logger.info("No API key available - skipping LLM-based directory analysis")
                return

            try:
                from .directory_classifier import LLMBasedDirectoryClassifier

                self.logger.info("Attempting LLM-based directory analysis...")
                llm_classifier = LLMBasedDirectoryClassifier.from_config(config)
                llm_exclusions = llm_classifier.analyze_directories(
                    self.repo_path,
                    already_excluded_directories=config.get("exclude_directories", []),
                )
                if llm_exclusions:
                    existing = config.get("exclude_directories", [])
                    config["exclude_directories"] = list(set(existing + llm_exclusions))
                    self.logger.info(
                        f"LLM analysis added {len(llm_exclusions)} additional exclusions"
                    )
                else:
                    self.logger.info(
                        "LLM analysis completed - no additional exclusions recommended"
                    )
            except Exception as e:
                self.logger.warning(f"LLM-based directory analysis failed: {e}")
                self.logger.info("Continuing with static directory analysis only")

        except Exception as e:
            self.logger.warning(f"Directory analysis failed: {e}")
            self.logger.info("Continuing without enhanced directory filtering")

    # ------------------------------------------------------------------
    # Issue filtering
    # ------------------------------------------------------------------

    def _initialize_unified_issue_filter(
        self, api_key: str, config: Dict[str, Any], enable_llm_filtering: bool = True
    ) -> None:
        """Initialize the unified filter, widening the allowed categories.

        The shared `CategoryBasedFilter` allows only `logicBug` and
        `performance`. Spindump analysis's highest-value findings are
        **concurrency** ones — main-thread blocking, lock contention, priority
        inversion — plus `resourceManagement` for excessive wake-ups. Without
        widening the list, a `"category": "concurrency"` finding about a stalled
        main thread is silently dropped before it ever reaches the report.

        The categories added here are exactly the four the Sb prompt tells the
        model to choose from.
        """
        extra = list(config.get("additional_allowed_categories") or [])
        for category in ("concurrency", "resourceManagement", "memoryManagement"):
            if category not in extra:
                extra.append(category)
        config = dict(config)
        config["additional_allowed_categories"] = extra

        if self.unified_issue_filter or not api_key:
            super()._initialize_unified_issue_filter(api_key, config, enable_llm_filtering)
            return

        try:
            from ..issue_filter import create_unified_filter
            from ..utils.output_directory_provider import get_output_directory_provider

            output_provider = get_output_directory_provider()
            artifacts_dir = output_provider.get_repo_artifacts_dir()

            file_content_provider = None
            try:
                file_content_provider = self.get_file_content_provider()
            except RuntimeError:
                self.logger.debug("FileContentProvider not available yet")

            self.unified_issue_filter = create_unified_filter(
                api_key=api_key,
                config=config,
                additional_allowed_categories=extra,
                dropped_issues_dir=os.path.join(artifacts_dir, "dropped_issues"),
                enable_llm_filtering=enable_llm_filtering,
                file_content_provider=file_content_provider,
                directory_tree_util=getattr(self, "directory_tree_util", None),
                repo_path=self.repo_path,
                artifacts_dir=os.path.join(artifacts_dir, "code_insights"),
            )
            self.logger.info(
                f"Unified issue filter initialized with additional categories: {extra}"
            )
        except Exception as e:  # noqa: BLE001 — filtering must never block a run
            self.logger.error(f"Failed to initialize unified issue filter: {e}")
            self.unified_issue_filter = None

    # ------------------------------------------------------------------
    # Work-item construction
    # ------------------------------------------------------------------

    def build_work_items(self, config: dict, spindump_file: str) -> List[SpindumpWork]:
        """Parse the spindump and turn selected threads into `SpindumpWork`.

        Four cheap non-LLM filters run here, in order, each logging what it
        dropped so reduced coverage is never silent:

          1. `processes` — only the processes named in the config (or `--processes`)
          2. idle filter — parked threads (`skip_idle_threads`, default on)
          3. `min_thread_samples` — sample-count floor
          4. `require_repo_files` — threads with no repo overlap at all
        """
        report = parse_spindump(spindump_file)
        self.logger.info(
            f"Parsed spindump with {len(report.processes)} processes and "
            f"{sum(len(p.threads) for p in report.processes)} threads"
        )

        process_names = self.process_overrides or config.get("processes") or []
        if not process_names:
            self.logger.error(
                "No processes selected. Set `processes` in the config or pass --processes; "
                "analyzing every process in a system-wide spindump is never the intent."
            )
            return []

        processes = report.select_processes(process_names)
        if not processes:
            self.logger.error(
                f"None of the configured processes {process_names} were found in the spindump"
            )
            return []
        self.logger.info(
            f"Selected {len(processes)} process(es): "
            f"{', '.join(p.display_name for p in processes)}"
        )

        # Idle filtering defaults to ON, including when the key is absent —
        # `config.get("skip_idle_threads")` would silently flip it off.
        if self.skip_idle_override is not None:
            skip_idle = self.skip_idle_override
        else:
            skip_idle = bool(config.get("skip_idle_threads", True))
        min_samples = int(config.get("min_thread_samples", 1))
        require_repo_files = bool(config.get("require_repo_files", True))
        self.logger.info(
            f"Thread pre-filters: skip_idle_threads={skip_idle}, "
            f"min_thread_samples={min_samples}, require_repo_files={require_repo_files}"
        )

        file_content_provider = None
        try:
            file_content_provider = self.get_file_content_provider()
        except RuntimeError:
            self.logger.warning(
                "FileContentProvider not available — frame→file resolution will yield "
                "grep seeds only"
            )
        resolver = FrameFileResolver(self.repo_path, file_content_provider)

        self._seed_knowledge_store(processes)

        work_items: List[SpindumpWork] = []
        for process in processes:
            threads, _stats = filter_idle_threads(
                process, skip_idle=skip_idle, min_samples=min_samples
            )
            skipped_no_overlap = 0
            # Thread ids are NOT unique within a process — a spindump reuses a
            # tid across recycled workqueue threads and prints merged ids like
            # `0x8064,0x8268,0x83c8`. Measured on the sample file: conversationd
            # shows `0x8064` on five separate threads. Without disambiguation
            # every one of them produces the same `spindump_id`, and their
            # result files overwrite each other on disk.
            seen_tids: Dict[str, int] = {}

            for thread in threads:
                resolution = resolver.resolve_thread(thread)
                if require_repo_files and not resolution.has_repo_overlap:
                    skipped_no_overlap += 1
                    continue

                spindump_id = self._make_spindump_id(process.name, thread.tid, seen_tids)
                work_items.append(
                    SpindumpWork(
                        process_name=process.name,
                        pid=process.pid,
                        thread_id=thread.tid,
                        thread_label=thread.label,
                        prompt_content=SpindumpPromptBuilder.build_thread_prompt(
                            process, thread
                        ),
                        callstack_data=SpindumpPromptBuilder.thread_display_data(
                            process, thread
                        ),
                        symbol_hints=SpindumpPromptBuilder.extract_symbol_hints(thread),
                        signature_text=SpindumpPromptBuilder.thread_signature(
                            process, thread
                        ),
                        spindump_id=spindump_id,
                        resolved_files=resolution.resolved_files,
                        unresolved_identifiers=resolution.unresolved_identifiers,
                        sample_count=thread.samples,
                    )
                )

            if skipped_no_overlap:
                self.logger.info(
                    f"[{process.display_name}] skipped {skipped_no_overlap} threads with "
                    "no repo-file overlap (set require_repo_files=false to analyze them)"
                )

        self.logger.info(f"Built {len(work_items)} thread work items")
        return work_items

    @staticmethod
    def _make_spindump_id(
        process_name: str, tid: str, seen_tids: Dict[str, int]
    ) -> str:
        """Build a per-run-unique id for one thread.

        Thread ids repeat within a process (recycled workqueue threads) and can
        be merged (`0x8064,0x8268,0x83c8`), so the raw tid is not a usable key.
        The first thread with a given tid keeps the plain id; later ones get a
        `-dupN` suffix. `seen_tids` is per-process state owned by the caller.

        Every character used here survives the subscriber's filename
        sanitizer, so two distinct ids can never collapse to one file.
        """
        safe_tid = tid.replace(",", "-")
        base = f"spindump_{process_name}_{safe_tid}"
        count = seen_tids.get(base, 0)
        seen_tids[base] = count + 1
        return base if count == 0 else f"{base}-dup{count + 1}"

    def _seed_knowledge_store(self, processes) -> None:
        """Record one `invariant` per selected process before the run starts.

        Gives Stage Sa binary→disk-path resolution for free instead of making
        it grep for every framework it encounters. Best-effort: a store failure
        must never block the analysis.
        """
        try:
            from ..core.knowledge import KnowledgeStore

            output_provider = get_output_directory_provider()
            db_path = os.path.join(output_provider.get_repo_artifacts_dir(), "knowledge.db")
            repo_name = os.path.basename(self.repo_path.rstrip("/"))
            store = KnowledgeStore(db_path=db_path, repo_name=repo_name)
        except Exception as exc:  # noqa: BLE001 — seeding is an optimization
            self.logger.debug(f"Could not open knowledge store for seeding: {exc}")
            return

        try:
            for process in processes:
                images = "\n".join(
                    f"- {name}: {path}" for name, path in sorted(process.binary_images.items())
                )
                details = (
                    f"Path: {process.path or 'unknown'}\n"
                    f"Bundle identifier: {process.identifier or 'none'}\n"
                    f"Binary images observed in this spindump:\n{images}"
                )
                store.record_learning(
                    subject="spindump",
                    kind="invariant",
                    entity_key=f"process::{process.name}",
                    summary=(
                        f"Process {process.name} [{process.pid}] was sampled from "
                        f"{process.path or 'an unknown path'}."
                    ),
                    details=details,
                    confidence=1.0,
                    function_name=process.name,
                    tags=["spindump-process"],
                )
            self.logger.info(
                f"Seeded knowledge store with {len(processes)} process invariant(s)"
            )
        except Exception as exc:  # noqa: BLE001
            self.logger.debug(f"Knowledge store seeding failed: {exc}")
        finally:
            try:
                store.close()
            except Exception as exc:  # noqa: BLE001
                self.logger.debug(f"Knowledge store close failed: {exc}")

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def _run_spindump_analysis(
        self, config: dict, spindump_file: str, api_key: str = None
    ) -> Tuple[int, int]:
        """Drive spindump analysis through the async `SpindumpPipeline`.

        Returns ``(successful, failed)`` — cache hits count as successful so the
        caller's progress accounting matches the trace analyzer's.
        """
        self.logger.info("Starting spindump analysis on thread callstacks...")

        if not self.token_tracker:
            llm_provider_type = get_llm_provider_type(config)
            self.token_tracker = TokenTracker(llm_provider_type)
            self.logger.info(
                f"Auto-initialized centralized token tracker for provider: {llm_provider_type}"
            )

        if not api_key:
            self.logger.warning("No API key available from config or Apple Connect token")
            self.logger.info("Skipping spindump analysis due to missing API key")
            return 0, 0

        self.api_key = api_key
        self.config = config

        # LLM-based issue filtering is disabled here for the same reason as in
        # trace analysis: the pipeline's Stage Sc already adjudicates findings.
        self._initialize_unified_issue_filter(api_key, config, enable_llm_filtering=False)
        self._initialize_publisher_subscriber()

        results_dir = self.get_results_directory()
        os.makedirs(f"{results_dir}/{SPINDUMP_ANALYSIS_DIR}", exist_ok=True)

        work_items = self.build_work_items(config, spindump_file)
        if not work_items:
            self.logger.info("No thread work items to analyze")
            return 0, 0

        # Registry pre-check — drop threads already analyzed in a prior run.
        unanalyzed: List[SpindumpWork] = []
        already = 0
        for work in work_items:
            if (
                self.analyzed_records_registry
                and work.signature_text
                and self.analyzed_records_registry.is_analyzed(work.signature_text)
            ):
                already += 1
                continue
            unanalyzed.append(work)
        self.logger.info(
            f"Found {already} already-analyzed threads, {len(unanalyzed)} unanalyzed"
        )

        limit = getattr(self, "num_threads_to_analyze", 0) or 0
        if limit > 0 and len(unanalyzed) > limit:
            self.logger.info(
                f"Will analyze {limit} of {len(unanalyzed)} unanalyzed threads "
                "(limited by --num-threads-to-analyze)"
            )
            unanalyzed = unanalyzed[:limit]
        else:
            self.logger.info(f"Will analyze all {len(unanalyzed)} unanalyzed threads")

        if not unanalyzed:
            self.logger.info("No unanalyzed threads found - all have already been processed")
            return 0, 0

        self.logger.info(
            f"Starting async pipeline with "
            f"{config.get('max_analysis_workers', SPINDUMP_ANALYZER_DEFAULT_WORKERS)} workers"
        )

        summary = asyncio.run(
            self._run_spindump_pipeline_async(
                config=config, api_key=api_key, work_items=unanalyzed
            )
        )

        successful = summary.successful + summary.cached
        failed = summary.failed
        self.logger.info(
            f"Spindump analysis completed. Success: {successful} "
            f"(new={summary.successful}, cached={summary.cached}), Failed: {failed}"
        )
        self._log_issue_accounting()

        if self.token_tracker and (successful > 0 or failed > 0):
            self.token_tracker.log_summary()

        return successful, failed

    async def _run_spindump_pipeline_async(
        self,
        *,
        config: dict,
        api_key: str,
        work_items: List[SpindumpWork],
    ) -> SpindumpRunSummary:
        """Build an `AnalysisSession` + `SpindumpPipeline` and analyze every thread.

        Cache check and publish route back to the sync publisher/registry
        through `to_thread`-wrapped callbacks, so no thread locks leak into the
        pipeline itself.
        """
        output_provider = get_output_directory_provider()
        output_base = (
            output_provider.get_custom_base_dir()
            if output_provider.is_configured()
            else os.path.dirname(output_provider.get_repo_artifacts_dir())
        )

        analysis_ctx = AnalysisContext.from_config(
            repo_path=self.repo_path,
            config=config,
            output_base_dir=output_base,
            api_key=api_key,
        )

        def _token_relay(input_tokens: int, output_tokens: int) -> None:
            if self.token_tracker is None:
                return
            with self._token_tracker_lock:
                self.token_tracker.add_token_usage(input_tokens, output_tokens)

        async def _cache_check(work: SpindumpWork) -> bool:
            return await asyncio.to_thread(self._cache_check_sync, work)

        async def _publish(work: SpindumpWork, issues: List[Dict[str, Any]]) -> bool:
            return await asyncio.to_thread(self._publish_result_sync, work, issues)

        file_content_provider = None
        try:
            file_content_provider = self.get_file_content_provider()
        except RuntimeError:
            self.logger.warning("FileContentProvider not available for the tool context")

        async with AnalysisSession.create(
            analysis_ctx,
            file_content_provider=file_content_provider,
            directory_tree_util=getattr(self, "directory_tree_util", None),
            analyzer_name=SPINDUMP_ANALYSIS_DIR,
            knowledge_subject="spindump",
        ) as session:
            pipeline = SpindumpPipeline(
                session,
                publish_callback=_publish,
                cache_check_callback=_cache_check,
                token_callback=_token_relay,
            )
            return await pipeline.analyze_threads(work_items)

    def _cache_check_sync(self, work: SpindumpWork) -> bool:
        """Sync cache lookup invoked from `_cache_check` in a worker thread.

        Two-step, mirroring the trace runner: the `AnalyzedRecordsRegistry`
        first, then the publisher's own prior-result stores.
        """
        try:
            if (
                self.analyzed_records_registry
                and work.signature_text
                and self.analyzed_records_registry.is_analyzed(work.signature_text)
            ):
                self.logger.info(f"Skipping {work.spindump_id} - already analyzed")
                return True

            if self.results_publisher:
                callstack_list = self._callstack_lines(work)
                if self.results_publisher.check_existing_trace(
                    work.spindump_id, callstack_list
                ):
                    self.logger.info(
                        f"Skipping {work.spindump_id} - already exists in prior result stores"
                    )
                    return True
        except Exception as e:  # noqa: BLE001 — cache check must not fail the run
            self.logger.warning(f"Cache check failed for {work.spindump_id}: {e}")
            return False

        return False

    def _publish_result_sync(
        self, work: SpindumpWork, issues: List[Dict[str, Any]]
    ) -> bool:
        """Apply the unified filter, publish, and update the registry — all sync."""
        if not self.results_publisher:
            self.logger.error("Publisher not available - cannot save analysis results")
            return False

        try:
            callstack_list = self._callstack_lines(work)
            repo_name = os.path.basename(self.repo_path.rstrip("/"))

            filtered_issues = list(issues)
            if self.unified_issue_filter and filtered_issues:
                filtered_issues = self.unified_issue_filter.filter_issues(filtered_issues)
                dropped = len(issues) - len(filtered_issues)
                if dropped:
                    self.logger.info(
                        f"Unified issue filter dropped {dropped} issues for {work.spindump_id}"
                    )
            with self._filter_counts_lock:
                self._issues_reported_by_llm += len(issues)
                self._issues_dropped_by_filter += len(issues) - len(filtered_issues)

            enhanced_result: Dict[str, Any] = {
                "results": filtered_issues,
                # `trace_id` is what the reused trace publisher keys on; keeping
                # it equal to `spindump_id` lets the inherited subscriber
                # re-hydrate results with no override.
                "trace_id": work.spindump_id,
                "spindump_id": work.spindump_id,
                "process_name": work.process_name,
                "pid": work.pid,
                "thread_id": work.thread_id,
                "thread_label": work.thread_label,
                "sample_count": work.sample_count,
                "callstack": callstack_list,
                "repo_name": repo_name,
            }
            if work.callstack_data:
                enhanced_result["callstack_data"] = work.callstack_data

            self.results_publisher.add_trace_result(
                repo_name=repo_name,
                trace_id=work.spindump_id,
                callstack=callstack_list,
                result=enhanced_result,
            )
            self.logger.info(f"Analysis result published for: {work.spindump_id}")

            if self.analyzed_records_registry and work.signature_text:
                with self._registry_lock:
                    self.analyzed_records_registry.add_analyzed(work.signature_text)

            return True
        except Exception as e:  # noqa: BLE001
            self.logger.error(f"Failed to publish result for {work.spindump_id}: {e}")
            return False

    def _log_issue_accounting(self) -> None:
        """Say where the findings went, so "zero improvements" is never silent.

        A run that ends with an empty report has two very different causes —
        the LLM genuinely cleared every thread, or the filters ate real
        findings — and telling them apart used to mean reading per-thread log
        lines and the `dropped_issues/` directory by hand.
        """
        with self._filter_counts_lock:
            reported = self._issues_reported_by_llm
            dropped = self._issues_dropped_by_filter
        kept = reported - dropped

        self.logger.info(
            f"Issue accounting: LLM reported {reported}, filters dropped {dropped}, "
            f"{kept} kept for the report"
        )
        if reported == 0:
            self.logger.info(
                "No issues reported by the LLM — every analyzed thread came back "
                "blameless. This is the expected outcome for parked threads; check "
                "prompts_sent/spindump_analysis/*_spindump_analysis.md to confirm the "
                "responses were empty arrays rather than parse failures."
            )
        elif kept == 0:
            self.logger.warning(
                f"All {reported} LLM-reported issues were dropped by the issue "
                "filters — the report will be empty even though the analysis found "
                "something. Inspect the JSON files under dropped_issues/ for the "
                "reason on each."
            )

    @staticmethod
    def _callstack_lines(work: SpindumpWork) -> List[str]:
        if not work.signature_text:
            return []
        return [line.strip() for line in work.signature_text.split("\n") if line.strip()]

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------

    def _generate_report(self, config: dict) -> Tuple[bool, Optional[str]]:
        """Generate the HTML report from published spindump analysis results."""
        self.logger.info("Starting spindump analysis report generation...")

        repo_path = self.repo_path
        results_dir = self.get_results_directory()
        analysis_out_dir = f"{results_dir}/{SPINDUMP_ANALYSIS_DIR}"
        project_name = config.get("project_name", DEFAULT_PROJECT_NAME)

        if not os.path.exists(analysis_out_dir):
            self.logger.warning(f"Analysis output directory not found: {analysis_out_dir}")
            return False, None

        try:
            if not self.results_publisher:
                self.logger.error("Publisher not available for report generation")
                return False, None

            repo_name = os.path.basename(self.repo_path.rstrip("/"))
            all_results = self.results_publisher.get_results(repo_name)
            if not all_results:
                self.logger.warning("No results found in publisher")
                return False, None

            all_issues = self._results_to_issues(all_results)
            self.logger.info(f"Found {len(all_issues)} total issues from publisher")

            all_issues = self._dedupe_issues(config, all_issues)

            exclude_directories = config.get("exclude_directories", [])
            assignment_stats, repo_hierarchy, issue_organizer, _ = organize_issues_complete(
                repo_path, all_issues, exclude_directories=exclude_directories
            )

            organized_file = f"{analysis_out_dir}/spindump_analysis_organized_issues.txt"
            self._write_organized_issues_file(
                output_file=organized_file,
                repo_path=repo_path,
                all_issues=all_issues,
                assignment_stats=assignment_stats,
                repo_hierarchy=repo_hierarchy,
                issue_organizer=issue_organizer,
                title="SPINDUMP ANALYSIS - ORGANIZED ISSUES BY DIRECTORY",
            )

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            if project_name and project_name != DEFAULT_PROJECT_NAME:
                report_filename = (
                    f"spindump_analysis_{project_name.replace(' ', '_')}_{timestamp}.html"
                )
            else:
                report_filename = f"spindump_analysis_{timestamp}.html"

            report_file_path = os.path.join(self.get_reports_directory(), report_filename)
            report_file = generate_html_report_with_callstacks(
                all_issues,
                output_file=report_file_path,
                project_name=f"{project_name} - Spindump Analysis",
            )

            stats = calculate_stats(all_issues)
            self.logger.info(f"Report generated successfully: {report_file}")
            self.logger.info("Report statistics:")
            self.logger.info(f"  Total Issues: {stats['total']}")
            self.logger.info(
                f"  Critical: {stats['critical']}, High: {stats['high']}, "
                f"Medium: {stats['medium']}, Low: {stats['low']}"
            )
            return True, report_file

        except Exception as e:
            self.logger.error(f"Error generating report: {e}")
            self.logger.error(f"Full traceback: {traceback.format_exc()}")
            return False, None

    @staticmethod
    def _results_to_issues(all_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Flatten published results into issues, attaching callstack context.

        Each issue gets `Callstack` (the thread signature text) and
        `original_callstack` (the structured thread payload) so the report's
        callstack overlay works with no template change.
        """
        all_issues: List[Dict[str, Any]] = []
        for result in all_results:
            callstack_data = result.get("callstack_data")
            callstack_list = result.get("callstack", [])
            callstack_text = "\n".join(callstack_list) if callstack_list else ""

            issues_list = None
            if isinstance(result.get("results"), list):
                issues_list = result["results"]
            elif isinstance(result.get("issues"), list):
                issues_list = result["issues"]

            if issues_list is None:
                all_issues.append(result)
                continue

            for issue in issues_list:
                if not isinstance(issue, dict):
                    continue
                if callstack_data and "original_callstack" not in issue:
                    issue["original_callstack"] = callstack_data
                if callstack_text and "Callstack" not in issue:
                    issue["Callstack"] = callstack_text
                # Carry thread identity onto the issue for report context when
                # the pipeline didn't already stamp it.
                for key in (
                    "spindump_id",
                    "process_name",
                    "pid",
                    "thread_id",
                    "thread_label",
                    "sample_count",
                ):
                    if key in result and key not in issue:
                        issue[key] = result[key]
                all_issues.append(issue)
        return all_issues

    def _dedupe_issues(self, config: dict, all_issues: list) -> list:
        """Semantic dedupe, then optional radar dedupe. Both are best-effort."""
        if config.get("enable_issue_deduplication", True) and all_issues:
            try:
                from hindsight.dedupers.issue_deduper import IssueDeduper

                output_provider = get_output_directory_provider()
                with IssueDeduper(
                    artifacts_dir=output_provider.get_repo_artifacts_dir(),
                    analyzer_type=SPINDUMP_ANALYSIS_DIR,
                    threshold=config.get("dedupe_threshold", 0.85),
                ) as deduper:
                    all_issues = deduper.dedupe(all_issues)
                    stats = deduper.get_stats()
                    self.logger.info(
                        f"Deduplication: {stats['total_input']} issues -> "
                        f"{stats['unique_output']} unique "
                        f"({stats['duplicates_removed']} duplicates removed: "
                        f"{stats['exact_matches']} exact, {stats['semantic_matches']} semantic)"
                    )
            except Exception as e:
                self.logger.warning(
                    f"Issue deduplication failed, continuing with all issues: {e}"
                )

        keyword = config.get("issue_dedupe_keyword")
        if keyword and all_issues:
            try:
                self.logger.info(f"Running radar deduplication with keyword: '{keyword}'")
                all_issues = self._run_radar_deduplication(all_issues, keyword)
            except Exception as e:
                self.logger.warning(f"Radar deduplication failed, continuing without it: {e}")

        return all_issues

    def _run_radar_deduplication(self, all_issues: list, keyword: str) -> list:
        """Annotate issues with matching radars. Delegates to the trace runner's
        implementation so the two analyzers can't drift apart."""
        from .trace_analyzer import TraceAnalysisRunner

        return TraceAnalysisRunner._run_radar_deduplication(self, all_issues, keyword)

    # ------------------------------------------------------------------
    # Entry points
    # ------------------------------------------------------------------

    def generate_report_from_existing_issues(
        self,
        config_file: str,
        repo_path: str,
        out_dir: str,
        issue_dedupe_keyword: str = None,
    ) -> bool:
        """Regenerate the report from results on disk, without running analysis."""
        try:
            self.logger.info("Starting report generation from existing spindump issues...")

            config = load_config_tolerant(config_file)
            config["issue_dedupe_keyword"] = issue_dedupe_keyword

            self.repo_path = repo_path
            config["path_to_repo"] = repo_path

            output_provider = get_output_directory_provider()
            output_provider.configure(repo_path, out_dir)
            self.logger.info(
                f"Configured OutputDirectoryProvider with repo_path: {repo_path}, "
                f"custom_base_dir: {out_dir}"
            )

            analysis_out_dir = f"{self.get_results_directory()}/{SPINDUMP_ANALYSIS_DIR}"
            if not os.path.exists(analysis_out_dir):
                self.logger.error(
                    f"Spindump analysis output directory not found: {analysis_out_dir}"
                )
                self.logger.info("Please run spindump analysis first or check the configuration.")
                return False

            self.logger.info("=== REPORT GENERATION FROM EXISTING SPINDUMP ISSUES ===")
            self._initialize_publisher_subscriber()

            report_success, report_file = self._generate_report(config)
            if report_success:
                self.logger.info("Report generation completed successfully!")
                self.logger.info(f"HTML report saved to: {report_file}")
                return True
            self.logger.warning("Report generation completed but no report was generated")
            return False

        except ConfigValidationError as e:
            error_code = AnalyzerErrorCode.ERROR_ANALYSIS_INVALID_CONFIG
            self.logger.error(f"[{error_code.value}] Configuration validation failed: {e}")
            print(f"\n❌ Report generation failed with error code: {error_code.value}")
            print(f"Error: {e}")
            return False
        except Exception as e:
            error_code = AnalyzerErrorCode.ERROR_INTERNAL_UNKNOWN
            self.logger.error(f"[{error_code.value}] Unexpected error: {e}")
            print(f"\n❌ Report generation failed with error code: {error_code.value}")
            print(f"Error: {e}")
            traceback.print_exc()
            return False

    def run(
        self,
        config_file: str,
        repo_path: str,
        spindump_file: str,
        out_dir: str,
        num_threads_to_analyze: int = SPINDUMP_ANALYZER_DEFAULT_THREADS,
        issue_dedupe_keyword: str = None,
        max_analysis_workers: int = SPINDUMP_ANALYZER_DEFAULT_WORKERS,
        processes: Optional[List[str]] = None,
        skip_idle_threads: Optional[bool] = None,
    ):
        """Main entry point for the Spindump Analysis tool.

        Sequence (no AST step, no summary-generation step — see module docstring):
          1. Load config, stash CLI-authoritative worker count
          2. Configure OutputDirectoryProvider
          3. Directory structure index + enhanced directory analysis
          4. AnalyzedRecordsRegistry
          5. Repo file index (`FileContentProvider.from_repo`)
          6. Parse → select → filter → build work items → run the pipeline
          7. Report generation
        """
        try:
            self.num_threads_to_analyze = num_threads_to_analyze
            self.process_overrides = list(processes) if processes else None
            self.skip_idle_override = skip_idle_threads

            self._start_sleep_prevention()

            self.logger.info(f"Loading configuration from: {config_file}")
            config = load_config_tolerant(config_file)
            config["issue_dedupe_keyword"] = issue_dedupe_keyword
            config["max_analysis_workers"] = max_analysis_workers
            self.logger.info(f"Using max_analysis_workers: {max_analysis_workers}")

            self.repo_path = repo_path
            config["path_to_repo"] = repo_path
            self.config_file = config_file

            output_provider = get_output_directory_provider()
            output_provider.configure(repo_path, out_dir)
            self.logger.info(
                f"Configured OutputDirectoryProvider with repo_path: {repo_path}, "
                f"custom_base_dir: {out_dir}"
            )

            api_key = get_api_key_from_config(config)

            self.logger.info("\n\n=== DIRECTORY STRUCTURE INDEX ===")
            self._ensure_directory_structure_index(repo_path)

            self.logger.info("\n\n=== ENHANCED DIRECTORY ANALYSIS ===")
            self._enhance_config_with_directory_analysis(config)

            dirname = os.path.basename(repo_path.rstrip("/"))
            registry_name = f"spindump_analysis_{dirname}"
            registry_dir = os.path.join(
                output_provider.get_repo_artifacts_dir(),
                SPINDUMP_ANALYSIS_DIR,
                "analyzed_records",
            )
            self.analyzed_records_registry = AnalyzedRecordsRegistry(
                registry_name, stored_results_directory=registry_dir
            )
            self.logger.info(
                f"Initialized AnalyzedRecordsRegistry with project name: {registry_name}"
            )
            stats = self.analyzed_records_registry.get_stats()
            self.logger.info(
                f"Registry stats: {stats['total_analyzed']} previously analyzed records"
            )

            prompts_dir = (
                f"{output_provider.get_repo_artifacts_dir()}/prompts_sent/"
                f"{SPINDUMP_ANALYSIS_DIR}"
            )
            self.logger.info(f"Prompt logging will land in: {prompts_dir}")

            self.logger.info("Configuration loaded successfully")
            self.logger.info(f"Repository path: {self.repo_path}")
            self.logger.info(f"Spindump file: {spindump_file}")
            self.logger.info(f"Number of threads to analyze: {num_threads_to_analyze}")

            # The repo file index is what replaces AST generation here: it is
            # what makes deterministic frame→repo-file narrowing possible.
            self.logger.info("\n\n=== REPOSITORY FILE INDEX ===")
            self.create_file_content_provider(Path(self.repo_path))

            self.logger.info("\n\n=== SPINDUMP ANALYSIS ===")
            successful, failed = self._run_spindump_analysis(config, spindump_file, api_key)
            self.logger.info(
                f"Spindump analysis completed. Successful: {successful}, Failed: {failed}"
            )

            self.logger.info("\n\n=== REPORT GENERATION ===")
            report_success, report_file = self._generate_report(config)
            if report_success:
                self.logger.info("Report generation completed successfully!")
                self.logger.info(f"HTML report saved to: {report_file}")
            else:
                self.logger.warning("Report generation completed but no report was generated")

            self.logger.info("Spindump analysis pipeline completed successfully!")

        except ConfigValidationError as e:
            error_code = AnalyzerErrorCode.ERROR_ANALYSIS_INVALID_CONFIG
            self.logger.error(f"[{error_code.value}] Configuration validation failed: {e}")
            print(f"\n❌ Analysis failed with error code: {error_code.value}")
            print(f"Error: {e}")
            sys.exit(1)
        except Exception as e:
            error_code = AnalyzerErrorCode.ERROR_INTERNAL_UNKNOWN
            self.logger.error(f"[{error_code.value}] Unexpected error: {e}")
            print(f"\n❌ Analysis failed with error code: {error_code.value}")
            print(f"Error: {e}")
            traceback.print_exc()
            sys.exit(1)
        finally:
            self._stop_sleep_prevention()


def build_arg_parser() -> argparse.ArgumentParser:
    """CLI surface. Exposed separately so tests can exercise flag parsing."""
    parser = argparse.ArgumentParser(
        description=(
            "Spindump Analysis Tool - parses a macOS/iOS spindump and analyzes the "
            "thread callstacks of selected processes with an LLM"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--config", "-c", required=True, help="Path to configuration file (JSON format)"
    )
    parser.add_argument("--repo", "-r", required=True, help="Path to repository directory")
    parser.add_argument("--spindump", "-s", help="Path to the spindump text file")
    parser.add_argument(
        "--num-threads-to-analyze",
        "-n",
        type=int,
        default=SPINDUMP_ANALYZER_DEFAULT_THREADS,
        help=(
            f"Number of threads to analyze (default: {SPINDUMP_ANALYZER_DEFAULT_THREADS}; "
            "0 = all)"
        ),
    )
    parser.add_argument(
        "--processes",
        nargs="+",
        default=None,
        metavar="NAME",
        help=(
            "Space-separated process names to analyze. Overrides the config's "
            "`processes` list. Matches process name, bundle identifier, or path basename."
        ),
    )
    parser.add_argument(
        "--out-dir",
        "-o",
        default=os.path.expanduser("~/llm_artifacts"),
        help="Output directory for analysis results and logs (default: ~/llm_artifacts)",
    )
    parser.add_argument(
        "--max-analysis-workers",
        type=int,
        default=SPINDUMP_ANALYZER_DEFAULT_WORKERS,
        help=(
            "Number of threads analyzed concurrently (LLM analysis fan-out). Overrides "
            f"'max_analysis_workers' in the config. Default: "
            f"{SPINDUMP_ANALYZER_DEFAULT_WORKERS}"
        ),
    )
    parser.add_argument(
        "--no-skip-idle-threads",
        action="store_true",
        help=(
            "Analyze parked/idle threads too. Idle filtering is ON by default because "
            "most threads in a spindump are waiting for their next event."
        ),
    )
    parser.add_argument(
        "--generate-report-from-existing-issues",
        action="store_true",
        help=(
            "Generate report from existing spindump analysis files without running "
            "analysis. Requires --config to locate artifacts."
        ),
    )
    parser.add_argument(
        "--issue-dedupe",
        type=str,
        default=None,
        metavar="KEYWORD",
        help=(
            "Run radar deduplication: download radars matching KEYWORD, then highlight "
            "matching issues in the HTML report"
        ),
    )
    return parser


def main():
    """Main entry point for spindump analysis."""
    args = build_arg_parser().parse_args()

    setup_default_logging()

    runner = SpindumpAnalysisRunner()

    try:
        config = load_config_tolerant(args.config)
    except Exception as e:
        print(f"Configuration loading failed: {e}")
        sys.exit(1)

    llm_provider_type = get_llm_provider_type(config)
    runner.set_token_tracker(TokenTracker(llm_provider_type))
    print(f"Auto-created TokenTracker for provider: {llm_provider_type}")

    if args.out_dir:
        repo_name = os.path.basename(args.repo.rstrip("/"))
        default_subscriber = SpindumpAnalysysResultsLocalFSSubscriber(args.out_dir)
        default_subscriber.set_repo_name(repo_name)
        runner.add_results_subscriber(default_subscriber)

    if args.generate_report_from_existing_issues:
        success = runner.generate_report_from_existing_issues(
            config_file=args.config,
            repo_path=args.repo,
            out_dir=args.out_dir,
            issue_dedupe_keyword=args.issue_dedupe,
        )
        sys.exit(0 if success else 1)

    if not args.spindump:
        print(
            "Error: --spindump is required when not using "
            "--generate-report-from-existing-issues"
        )
        sys.exit(1)

    runner.run(
        config_file=args.config,
        repo_path=args.repo,
        spindump_file=args.spindump,
        out_dir=args.out_dir,
        num_threads_to_analyze=args.num_threads_to_analyze,
        issue_dedupe_keyword=args.issue_dedupe,
        max_analysis_workers=args.max_analysis_workers,
        processes=args.processes,
        # Only pass an override when the flag was actually given, so the config
        # (and its `.get(..., True)` default) stays authoritative otherwise.
        skip_idle_threads=False if args.no_skip_idle_threads else None,
    )

    tracker = runner.get_token_tracker()
    if tracker:
        input_tokens, output_tokens = tracker.get_total_token_usage()
        total = input_tokens + output_tokens
        if total > 0:
            print("\n=== TOKEN USAGE SUMMARY ===")
            print(f"Input Tokens:  {input_tokens:,}")
            print(f"Output Tokens: {output_tokens:,}")
            print(f"Total Tokens:  {total:,}")
            print(f"Provider:      {tracker.llm_provider_type}")
            print("=" * 27)


if __name__ == "__main__":
    main()

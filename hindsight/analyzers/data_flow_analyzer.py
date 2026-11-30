#!/usr/bin/env python3
# Created by Sridhar Gurivireddy
"""
Data Flow Analyzer - Generates call trees from AST call graphs.

This analyzer:
1. Uses LLM-based directory classification to identify directories to ignore
2. Generates AST call graphs (similar to code_analyzer)
3. Generates call trees from the call graphs
4. Checks data flows for logic bugs (default, --check-data-flows)
4-7. With --check-vulnerabilities, finds source-to-sink security flows and checks
   them against the CWE catalog

Every step uses the include_directories / exclude_directories / exclude_files
filters of the --config JSON (data_flow/analysis_filters.py). The LLM steps can
use the per-repo FTS5 knowledge store (data_flow/knowledge_toolset.py), and
--num-data-flows-to-analyze caps the data flows the LLM analyzes anew in one run.

The data flow check (data_flow/internal_flows/) runs by default, or when
--check-data-flows is passed: state access extraction, data-flow graph, data item
prioritization, function contracts, deterministic pre-checks, LLM logic checks
and verification. It writes state_accesses.json ... internal_flow_issues.json
to data_flow_analysis/ and an internal_flow_analysis_*.html report.
See docs/DATA_FLOW_ANALYZER.md ("Data Flows").

The security Steps 4-7 run only with --check-vulnerabilities. Pass both flags to
run both checks in one run.

Usage:
    python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo
    python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --check-vulnerabilities

Example:
    python -m hindsight.analyzers.data_flow_analyzer \\
        --config ~/configs/my_project.json \\
        --repo ~/projects/my_project \\
        --out-dir ~/llm_artifacts
"""

import asyncio
import json
import os
import shutil
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from .analysis_runner import AnalysisRunner
from .analysis_runner_mixins import UnifiedIssueFilterMixin, ReportGeneratorMixin
from .base_analyzer import BaseAnalyzer
from .directory_classifier import DirectoryClassifier
from .data_flow.analysis_filters import AnalysisFilters, filters_changed, save_filters
from .data_flow.cli_args import build_arg_parser
from .data_flow.knowledge_toolset import KNOWLEDGE_DB_FILE, open_knowledge_store
from .data_flow.llm_stages import LLMStageContext, run_llm_stages
from .data_flow.vulnerability_report_writer import load_vulnerabilities, write_vulnerability_report

from ..core.constants import (
    NESTED_CALL_GRAPH_FILE,
    EXTERNAL_INPUT_DEFAULT_WORKERS,
)
from ..core.lang_util.call_tree_util import CallTreeGenerator
from ..core.exceptions import HindsightError, ConfigurationError, AnalysisError
from ..utils.config_util import (
    ConfigValidationError,
    load_and_validate_config,
)
from ..utils.log_util import setup_default_logging, get_logger
from ..utils.output_directory_provider import get_output_directory_provider

# Add the project root to Python path for imports
project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

# Initialize logging at module level
setup_default_logging()
logger = get_logger(__name__)


class DataFlowAnalyzer(BaseAnalyzer):
    """Analyzer that generates call trees from AST call graphs."""

    def __init__(self):
        super().__init__()
        self.call_tree_generator: Optional[CallTreeGenerator] = None
        self.max_depth: int = 20
        self.sort_by_depth: bool = True

    def name(self) -> str:
        return "DataFlowAnalyzer"

    def initialize(self, config: Mapping[str, Any]) -> None:
        """Setup and prepare for analysis."""
        super().initialize(config)
        self.max_depth = config.get('max_call_depth', 20)
        self.sort_by_depth = config.get('sort_by_depth', True)
        self.call_tree_generator = CallTreeGenerator(
            max_depth=self.max_depth,
            sort_by_depth=self.sort_by_depth
        )

    def analyze_function(self, func_record: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        """
        Not used for data flow analysis - this analyzer works on the entire call graph.
        
        The data flow analyzer generates call trees from the complete call graph,
        rather than analyzing individual functions.
        """
        return None

    def finalize(self) -> None:
        """Cleanup after analysis."""
        pass

    def pull_results_from_directory(self, artifacts_dir: str) -> Dict[str, Any]:
        """
        Pull data flow analysis results from the provided artifacts directory.

        Args:
            artifacts_dir: Path to the artifacts directory containing analysis results

        Returns:
            Dictionary containing:
            - 'results': Call tree data
            - 'statistics': Graph statistics
            - 'summary': Summary information
        """
        # For data flow analyzer, results are stored in data_flow_analysis/ subdirectory
        data_flow_dir = os.path.join(artifacts_dir, "data_flow_analysis")
        
        results = {
            'call_tree': None,
            'statistics': {},
            'summary': {
                'analyzer': self.name(),
                'analysis_directory': data_flow_dir
            }
        }
        
        # Load call tree JSON if it exists
        call_tree_path = os.path.join(data_flow_dir, "call_tree.json")
        if os.path.exists(call_tree_path):
            try:
                with open(call_tree_path, 'r') as f:
                    results['call_tree'] = json.load(f)
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(f"Failed to load call tree: {e}")
        
        # Load statistics if they exist
        stats_path = os.path.join(data_flow_dir, "call_graph_statistics.json")
        if os.path.exists(stats_path):
            try:
                with open(stats_path, 'r') as f:
                    results['statistics'] = json.load(f)
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(f"Failed to load statistics: {e}")
        
        return results


class DataFlowAnalysisRunner(UnifiedIssueFilterMixin, ReportGeneratorMixin, AnalysisRunner):
    """Main runner class for data flow analysis.
    
    Uses UnifiedIssueFilterMixin for shared issue filter initialization.
    Uses ReportGeneratorMixin for shared report generation functionality.
    """

    def __init__(self):
        """Initialize the runner with logging setup."""
        super().__init__()
        self.call_tree_generator: Optional[CallTreeGenerator] = None
        # Per-run knowledge store (opened in run(), closed when it ends); None if unavailable.
        self.knowledge_store = None

    def get_default_data_flow_paths(self, repo_path: str, output_base_dir: str = None) -> dict:
        """
        Get default output paths for data flow analysis.

        Args:
            repo_path: Path to the repository
            output_base_dir: Optional output base directory

        Returns:
            Dictionary containing default paths for data flow analysis
        """
        try:
            output_provider = get_output_directory_provider()
            artifacts_dir = output_provider.get_repo_artifacts_dir()
            data_flow_dir = os.path.join(artifacts_dir, "data_flow_analysis")
        except RuntimeError:
            # Fallback to parameter-based approach
            if output_base_dir:
                repo_name = os.path.basename(repo_path.rstrip('/'))
                data_flow_dir = os.path.join(
                    os.path.expanduser(output_base_dir),
                    repo_name,
                    "data_flow_analysis"
                )
            else:
                from ..utils.file_util import get_artifacts_temp_subdir_path
                data_flow_dir = get_artifacts_temp_subdir_path(
                    repo_path, "data_flow_analysis", output_base_dir
                )

        return {
            'data_flow_dir': data_flow_dir,
            'call_tree_json': os.path.join(data_flow_dir, "call_tree.json"),
            'call_tree_text': os.path.join(data_flow_dir, "call_tree.txt"),
            'statistics_file': os.path.join(data_flow_dir, "call_graph_statistics.json")
        }

    def _run_directory_classification(self, config: dict) -> None:
        """
        Run DirectoryClassifier to get enhanced exclusions.
        
        This method:
        1. Runs DirectoryClassifier (static + LLM-based) to get enhanced exclude directories
        2. Updates config with the enhanced exclusions
        
        Args:
            config: Configuration dictionary
        """
        repo_path = config['path_to_repo']
        include_directories = config.get('include_directories', [])
        user_exclude_directories = config.get('exclude_directories', [])
        
        self.logger.info("Running DirectoryClassifier to get enhanced exclusions...")
        self.logger.info(f"Repository: {repo_path}")
        self.logger.info(f"User-provided include directories: {include_directories}")
        self.logger.info(f"User-provided exclude directories: {user_exclude_directories}")
        
        try:
            # Run enhanced directory exclusion (static + LLM-based)
            enhanced_exclude_dirs = self.get_enhanced_exclude_directories(
                repo_path=repo_path,
                config=config,
                user_provided_include_list=include_directories,
                user_provided_exclude_list=user_exclude_directories
            )
            
            self.logger.info(f"DirectoryClassifier complete:")
            self.logger.info(f"  User-provided exclusions: {len(user_exclude_directories)}")
            self.logger.info(f"  Enhanced exclusions (static + LLM): {len(enhanced_exclude_dirs)}")
            
            if enhanced_exclude_dirs:
                self.logger.info(f"  Directories to exclude: {sorted(enhanced_exclude_dirs)[:10]}{'...' if len(enhanced_exclude_dirs) > 10 else ''}")
            
            # Update config with enhanced exclusions
            config['exclude_directories'] = enhanced_exclude_dirs
            self.logger.info("Updated config with enhanced exclude directories")
            
        except Exception as e:
            self.logger.warning(f"DirectoryClassifier failed, using user-provided exclusions: {e}")

    def _generate_call_tree(self, config: dict) -> Dict[str, Any]:
        """
        Generate call tree from the AST call graph.
        
        Args:
            config: Configuration dictionary
            
        Returns:
            Dictionary containing call tree and metadata
        """
        self.logger.info("Generating call tree from AST call graph...")
        
        # Get paths
        ast_call_graph_dir = config['astCallGraphDir']
        nested_call_graph_path = os.path.join(ast_call_graph_dir, NESTED_CALL_GRAPH_FILE)
        
        # Check if call graph exists
        if not os.path.exists(nested_call_graph_path):
            self.logger.error(f"Call graph file not found: {nested_call_graph_path}")
            return {}
        
        # Initialize call tree generator with sorting option
        max_depth = config.get('max_call_depth', 20)
        sort_by_depth = config.get('sort_by_depth', True)
        self.call_tree_generator = CallTreeGenerator(
            max_depth=max_depth,
            sort_by_depth=sort_by_depth
        )
        
        # Load and generate
        self.call_tree_generator.load_from_json(nested_call_graph_path)
        call_tree = self.call_tree_generator.generate_call_tree()
        
        # Get output paths
        data_flow_paths = self.get_default_data_flow_paths(
            config['path_to_repo'],
            config.get('output_base_dir')
        )
        
        # Create output directory
        os.makedirs(data_flow_paths['data_flow_dir'], exist_ok=True)
        
        # Write outputs
        self.call_tree_generator.write_json(
            data_flow_paths['call_tree_json'],
            pretty=True
        )
        self.logger.info(f"Call tree JSON written to: {data_flow_paths['call_tree_json']}")
        
        show_location = config.get('show_location', True)
        self.call_tree_generator.write_text(
            data_flow_paths['call_tree_text'],
            show_location=show_location
        )
        self.logger.info(f"Call tree text written to: {data_flow_paths['call_tree_text']}")
        
        # Write statistics
        stats = self.call_tree_generator.get_statistics()
        with open(data_flow_paths['statistics_file'], 'w') as f:
            json.dump(stats, f, indent=2)
        self.logger.info(f"Statistics written to: {data_flow_paths['statistics_file']}")
        
        # Print statistics to console
        self.logger.info("\n=== CALL GRAPH STATISTICS ===")
        self.logger.info(f"  Number of Nodes: {stats['num_nodes']}")
        self.logger.info(f"  Number of Edges: {stats['num_edges']}")
        self.logger.info(f"  Graph Depth: {stats['graph_depth']}")
        self.logger.info(f"  Leaf Nodes: {stats['num_leaf_nodes']}")
        self.logger.info(f"  Root Nodes: {stats['num_root_nodes']}")
        self.logger.info(f"  Total Paths (DAG): {stats['total_paths']}")
        self.logger.info(f"  Mean Edges/Node: {stats['mean_edges_per_node']:.2f}")
        
        return call_tree

    def _clean_repo_artifacts(
        self, repo_artifacts_dir: str, output_base_dir: Optional[str], clean_knowledge: bool = False
    ) -> None:
        """
        Delete the repository's artifacts directory for a clean run.

        Refuses to delete the output base directory itself, the filesystem root,
        or the user's home directory, in case the repo name resolves to empty.

        Keeps `knowledge.db` (and its `-wal` / `-shm` files) unless `clean_knowledge`
        is set: the code, diff, and trace analyzers also learn into it for this repo,
        so a plain `--clean` must not wipe what they learned.
        """
        target = os.path.realpath(repo_artifacts_dir)
        protected = {os.path.realpath(os.sep), os.path.realpath(os.path.expanduser("~"))}
        if output_base_dir:
            protected.add(os.path.realpath(output_base_dir))
        if target in protected:
            raise RuntimeError(f"Refusing to clean protected directory: {target}")

        if not os.path.isdir(target):
            self.logger.info(f"Clean run requested - no existing artifacts at {target}")
            return

        if clean_knowledge:
            self.logger.info(f"Clean run requested - deleting existing artifacts (including knowledge.db) at {target}")
            shutil.rmtree(target)
            return

        self.logger.info(
            f"Clean run requested - deleting existing artifacts at {target}, keeping {KNOWLEDGE_DB_FILE} "
            "(shared with the code, diff, and trace analyzers for this repo)"
        )
        keep = {KNOWLEDGE_DB_FILE, f"{KNOWLEDGE_DB_FILE}-wal", f"{KNOWLEDGE_DB_FILE}-shm"}
        for entry in os.listdir(target):
            if entry in keep:
                continue
            entry_path = os.path.join(target, entry)
            if os.path.isdir(entry_path) and not os.path.islink(entry_path):
                shutil.rmtree(entry_path)
            else:
                os.remove(entry_path)

    def generate_report_from_existing_issues(
        self,
        repo_path: str,
        out_dir: str,
        check_data_flows: bool = True,
        check_vulnerabilities: bool = False,
    ) -> bool:
        """
        Write the HTML reports from the findings of a previous run, without running any analysis.

        With `check_data_flows`, write the data flow report from internal_flow_issues.json.
        With `check_vulnerabilities`, write the Step 7 report from vulnerabilities.json.

        Returns:
            True if every requested report was written, False if any has no findings on disk to report.
        """
        output_base_dir = os.path.abspath(out_dir) if out_dir else out_dir
        get_output_directory_provider().configure(repo_path, output_base_dir)
        data_flow_dir = self.get_default_data_flow_paths(repo_path, output_base_dir)['data_flow_dir']
        project_name = os.path.basename(repo_path.rstrip('/'))

        success = True
        if check_data_flows:
            from .data_flow.internal_flows.internal_flow_report_writer import regenerate_internal_flow_report
            success = regenerate_internal_flow_report(
                data_flow_dir, self.get_reports_directory(), project_name, self.logger
            ) and success
        if check_vulnerabilities:
            success = self._generate_vulnerability_report_from_existing_issues(
                data_flow_dir, project_name
            ) and success
        return success

    def _generate_vulnerability_report_from_existing_issues(self, data_flow_dir: str, project_name: str) -> bool:
        """Write the Step 7 report from vulnerabilities.json. Returns False if there are no findings on disk."""
        self.logger.info("=== REPORT GENERATION FROM EXISTING DATA FLOW FINDINGS ===")
        try:
            findings = load_vulnerabilities(data_flow_dir)
        except (OSError, ValueError) as e:
            self.logger.error(f"Failed to load existing findings: {e}")
            return False
        if findings is None:
            self.logger.error(f"No vulnerabilities.json found in {data_flow_dir}")
            self.logger.info("Run the data flow analysis with --check-vulnerabilities first.")
            return False

        report_path = write_vulnerability_report(findings, self.get_reports_directory(), project_name)
        self.logger.info(f"HTML report with {len(findings)} findings saved to: {report_path}")
        return True

    def run(
        self,
        config_dict: Dict[str, Any],
        repo_path: str,
        out_dir: str,
        force_recreate_ast: bool = False,
        exclude_directories: List[str] = None,
        include_directories: List[str] = None,
        exclude_files: List[str] = None,
        max_call_depth: int = 20,
        show_location: bool = True,
        sort_by_depth: bool = True,
        max_workers: int = EXTERNAL_INPUT_DEFAULT_WORKERS,
        enable_cwe_analysis: bool = True,
        clean: bool = False,
        clean_knowledge: bool = False,
        check_data_flows: bool = True,
        check_vulnerabilities: bool = False,
        num_data_flows_to_analyze: Optional[int] = None,
    ):
        """
        Main entry point for the Data Flow Analyzer.

        Args:
            config_dict: Configuration dictionary
            repo_path: Path to repository directory
            out_dir: Output directory
            force_recreate_ast: Force recreation of AST call graphs
            exclude_directories: List of directories to exclude
            include_directories: List of directories to include
            exclude_files: List of files to exclude
            max_call_depth: Maximum depth for call tree generation
            show_location: Show file locations in text output
            sort_by_depth: Sort branches by depth (longest first, default: True)
            max_workers: Number of parallel workers for external input analysis
            enable_cwe_analysis: Enable CWE vulnerability analysis on candidate flows
            clean: Delete existing repo artifacts before running (implies force_recreate_ast).
                Keeps knowledge.db; pass clean_knowledge to reset it too.
            clean_knowledge: Delete knowledge.db along with the other repo artifacts
                (implies clean and force_recreate_ast)
            check_data_flows: Check internal data flows for logic bugs (default: True)
            check_vulnerabilities: Check source-to-sink flows for security vulnerabilities
                (Steps 4-7, default: False)
            num_data_flows_to_analyze: Most data flows without a cached result for the LLM to
                analyze in this run (internal-flow units of work, or Step 7 candidate flows);
                None means no limit
        """
        # Merge include/exclude directories and excluded files from config and params
        filters = AnalysisFilters.from_config_and_args(
            config_dict, include_directories, exclude_directories, exclude_files
        )
        computed_include_directories = filters.include_directories
        computed_exclude_directories = filters.exclude_directories
        computed_exclude_files = filters.exclude_files

        self.logger.info(f"Arguments passed to runner.run:")
        self.logger.info(f"  config_dict: {config_dict}")
        self.logger.info(f"  repo_path: {repo_path}")
        self.logger.info(f"  out_dir: {out_dir}")
        self.logger.info(f"  force_recreate_ast: {force_recreate_ast}")
        self.logger.info(f"  clean: {clean}")
        self.logger.info(f"  exclude_directories: {computed_exclude_directories}")
        self.logger.info(f"  include_directories: {computed_include_directories}")
        self.logger.info(f"  exclude_files: {computed_exclude_files}")
        self.logger.info(f"  max_call_depth: {max_call_depth}")
        self.logger.info(f"  show_location: {show_location}")
        self.logger.info(f"  sort_by_depth: {sort_by_depth}")
        self.logger.info(f"  check_data_flows: {check_data_flows}")
        self.logger.info(f"  check_vulnerabilities: {check_vulnerabilities}")
        self.logger.info(f"  num_data_flows_to_analyze: {num_data_flows_to_analyze}")

        try:
            # Start sleep prevention early to keep Mac awake during entire analysis
            self._start_sleep_prevention()

            config = config_dict.copy()

            # Set repo_path in config
            config['path_to_repo'] = repo_path
            config['max_call_depth'] = max_call_depth
            config['show_location'] = show_location
            config['sort_by_depth'] = sort_by_depth
            config['enable_cwe_analysis'] = enable_cwe_analysis
            config['num_data_flows_to_analyze'] = num_data_flows_to_analyze

            # Set merged directories and files
            config['exclude_directories'] = computed_exclude_directories
            config['include_directories'] = computed_include_directories
            config['exclude_files'] = computed_exclude_files

            # Determine the output base directory
            output_base_dir = out_dir
            if output_base_dir:
                output_base_dir = os.path.abspath(output_base_dir)
                self.logger.info(f"Using output directory: {output_base_dir}")
                os.makedirs(output_base_dir, exist_ok=True)

            # Initialize OutputDirectoryProvider singleton early
            output_provider = get_output_directory_provider()
            output_provider.configure(repo_path, output_base_dir)
            self.logger.info(f"Configured OutputDirectoryProvider with repo_path: {repo_path}, output_base_dir: {output_base_dir}")

            # Clean run: wipe this repo's artifacts so every step regenerates from scratch
            if clean or clean_knowledge:
                self._clean_repo_artifacts(
                    output_provider.get_repo_artifacts_dir(), output_base_dir, clean_knowledge=clean_knowledge
                )
                force_recreate_ast = True

            self.knowledge_store = open_knowledge_store(
                output_provider.get_repo_artifacts_dir(), os.path.basename(repo_path.rstrip('/'))
            )

            # Artifacts built with other directory/file filters cover other code: rebuild them
            data_flow_paths = self.get_default_data_flow_paths(
                config['path_to_repo'], config.get('output_base_dir')
            )
            if not force_recreate_ast and filters_changed(data_flow_paths['data_flow_dir'], filters):
                self.logger.info(
                    "Directory/file filters differ from the ones the existing artifacts were built with "
                    "(or were not recorded) - rebuilding the AST, call tree and candidate flows"
                )
                force_recreate_ast = True

            # Step 0: Directory Structure Index (before any analysis)
            self.logger.info("\n\n=== DIRECTORY STRUCTURE INDEX ===")
            self._ensure_directory_structure_index(repo_path)

            # Set default output directories using base class path methods
            ast_paths = self.get_default_ast_output_paths()
            config['astCallGraphDir'] = ast_paths['code_insights_dir']

            # Step 1: Directory Classification (LLM-based)
            self.logger.info("\n\n=== DIRECTORY CLASSIFICATION ===")
            self._run_directory_classification(config)

            # Step 2: AST Generation
            self.logger.info("\n\n=== AST CALL GRAPH GENERATION ===")
            
            ast_files_exist = self._check_existing_ast_files(config)
            
            if force_recreate_ast:
                self.logger.info("Force recreate AST flag is set - will regenerate AST call graphs")
                should_generate = True
            elif ast_files_exist:
                self.logger.info("Existing AST call graph files detected - reusing existing artifacts")
                should_generate = False
            else:
                self.logger.info("No existing AST files found - will generate new ones")
                should_generate = True

            if should_generate:
                # Generate AST call graph
                nested_call_graph_path = self._generate_ast_call_graph(config)
                self.logger.info("AST call graph generation completed successfully!")
            else:
                self.logger.info("Skipping AST call graph generation - using existing files")

            # Step 3: Call Tree Generation
            self.logger.info("\n\n=== CALL TREE GENERATION ===")
            call_tree_path = data_flow_paths['call_tree_json']

            if not force_recreate_ast and os.path.exists(call_tree_path):
                self.logger.info(f"Existing call tree found - loading from {call_tree_path}")
                with open(call_tree_path, 'r') as f:
                    call_tree = json.load(f)
            else:
                call_tree = self._generate_call_tree(config)
            
            if call_tree:
                save_filters(data_flow_paths['data_flow_dir'], filters)
                metadata = call_tree.get('metadata', {})
                self.logger.info(f"\nCall tree generation completed!")
                self.logger.info(f"  Total functions: {metadata.get('total_functions', 0)}")
                self.logger.info(f"  Root nodes: {metadata.get('total_root_nodes', 0)}")
                self.logger.info(f"  DAG edges: {metadata.get('dag_edges_count', 0)}")

            # Data flow check (logic bugs, default) and/or the security Steps 4-7
            # (--check-vulnerabilities) run inside one asyncio.run scope, sharing
            # one AsyncLLMClient (Phase 2.3 of the remediation plan).
            llm_stage_ctx = LLMStageContext(
                logger=self.logger,
                get_data_flow_paths=self.get_default_data_flow_paths,
                get_reports_directory=self.get_reports_directory,
                knowledge_store=self.knowledge_store,
            )
            asyncio.run(run_llm_stages(
                llm_stage_ctx,
                config,
                call_tree,
                max_workers,
                check_data_flows,
                check_vulnerabilities,
                force_recreate_ast,
            ))

            self.logger.info("\n\nData flow analysis pipeline completed successfully!")

        except ConfigValidationError as e:
            self.logger.error(f"Configuration validation failed: {e}")
            raise ConfigurationError(f"Configuration validation failed: {e}") from e
        except HindsightError:
            raise
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}")
            raise AnalysisError(f"Unexpected error: {e}") from e
        finally:
            # Always stop sleep prevention when done
            self._stop_sleep_prevention()
            if self.knowledge_store is not None:
                self.knowledge_store.close()
                self.knowledge_store = None


def main():
    """Main entry point."""
    args = build_arg_parser().parse_args()

    # Setup logging
    setup_default_logging()

    # Load config
    logger.info(f"Loading configuration from: {args.config}")
    try:
        config = load_and_validate_config(args.config)
    except ConfigValidationError as e:
        logger.error(f"Configuration validation failed: {e}")
        sys.exit(1)

    # Create and run analyzer
    runner = DataFlowAnalysisRunner()

    # Data flows are checked by default; --check-vulnerabilities alone checks only vulnerabilities
    check_data_flows = args.check_data_flows or not args.check_vulnerabilities

    if args.generate_report_from_existing_issues:
        success = runner.generate_report_from_existing_issues(
            repo_path=args.repo,
            out_dir=args.out_dir,
            check_data_flows=check_data_flows,
            check_vulnerabilities=args.check_vulnerabilities,
        )
        sys.exit(0 if success else 1)

    try:
        runner.run(
            config_dict=config,
            repo_path=args.repo,
            out_dir=args.out_dir,
            force_recreate_ast=args.force_recreate_ast,
            exclude_directories=args.exclude_directories,
            include_directories=args.include_directories,
            exclude_files=args.exclude_files,
            max_call_depth=args.max_call_depth,
            show_location=args.show_location,
            sort_by_depth=args.sort_by_depth,
            max_workers=args.workers,
            enable_cwe_analysis=not args.no_cwe_analysis,
            clean=args.clean,
            clean_knowledge=args.clean_knowledge,
            check_data_flows=check_data_flows,
            check_vulnerabilities=args.check_vulnerabilities,
            num_data_flows_to_analyze=args.num_data_flows_to_analyze,
        )
    except ConfigurationError as e:
        print(f"\n❌ Analysis failed with configuration error")
        print(f"Error: {e}")
        sys.exit(1)
    except HindsightError as e:
        print(f"\n❌ Analysis failed with unexpected error")
        print(f"Error: {e}")
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()

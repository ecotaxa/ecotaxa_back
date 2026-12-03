# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
import time
from threading import Event, Thread
from typing import Optional, Union

from API_operations.Prediction import PredictForProject
from BG_operations.JobsManager import JobsManager
from helpers.DynamicLogs import get_logger

logger = get_logger(__name__)

JOB_INTERVAL = 2
STUCK_PREDICTION_CHECK_INTERVAL = 60


class BackgroundWorker:
    """
    A dedicated thread/process to manage background entities, such as jobs.
    A single instance exists per EcoTaxa app, either in production or in development.
    """

    def __init__(self) -> None:
        # Don't run predictions, they are left to a specialized runner
        JobsManager.FILTER = [PredictForProject.JOB_TYPE]
        self.the_thread: Optional[Thread] = None
        self.stop_event: Event = Event()
        self.launch_at_interval(JOB_INTERVAL)

    def launch_at_interval(self, interval: Union[int, float]) -> None:
        """Launch periodic background worker thread if not already running."""
        if self.the_thread is not None and self.the_thread.is_alive():
            return

        self.stop_event.clear()
        self.the_thread = Thread(
            target=self.run_loop,
            args=(interval,),
            name=f"BgWkThread",
            daemon=True,
        )
        self.the_thread.start()

    def run_loop(self, interval: Union[int, float]) -> None:
        """Continuous loop checking for background work."""
        try:
            with JobsManager() as sce:
                sce.fail_running_jobs()
        except Exception as e:
            logger.exception("Job fail_running_jobs() exception: %s", e)

        last_stuck_check = time.monotonic()
        while not self.stop_event.wait(timeout=interval):
            try:
                with JobsManager() as sce:
                    sce.run_one()
            except Exception as e:
                logger.exception("Job run() exception: %s", e)

            now_mono = time.monotonic()
            if now_mono - last_stuck_check >= STUCK_PREDICTION_CHECK_INTERVAL:
                last_stuck_check = now_mono
                try:
                    with JobsManager() as sce:
                        sce.fail_stuck_prediction_jobs()
                except Exception as e:
                    logger.exception(
                        "Job fail_stuck_prediction_jobs() exception: %s", e
                    )

        # Exiting thread after being signaled to stop
        JobsManager.wait_runners()

    def shutdown(self) -> None:
        """
        Clean close of multi-threading resources: Runner, Thread, and Event.
        """
        self.stop_event.set()
        if self.the_thread is not None:
            if self.the_thread.is_alive():
                self.the_thread.join(timeout=5)
            self.the_thread = None

        JobsManager.shutdown()

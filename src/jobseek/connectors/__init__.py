"""Connector package for HK job boards, email alerts, and browser capture."""

from jobseek.connectors.base import BaseConnector, FetchOutcome
from jobseek.connectors.ctgoodjobs import CTgoodjobsConnector
from jobseek.connectors.google_jobs import GoogleJobsConnector
from jobseek.connectors.jobsdb import JobsDBConnector
from jobseek.connectors.linkedin import LinkedInConnector

__all__ = [
    "BaseConnector",
    "CTgoodjobsConnector",
    "FetchOutcome",
    "GoogleJobsConnector",
    "JobsDBConnector",
    "LinkedInConnector",
]

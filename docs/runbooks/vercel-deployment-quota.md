# Vercel deployment quota and authorization

FlowOps' supported full-topology deployment candidates are Fly and protected
Compose. A Vercel Git integration can independently attempt previews on branch
pushes, even when GitHub CI passes. The observed Vercel status pointed to the
build-rate-limit dashboard. No account usage figures have been inspected.

Both the repository root and command-center root contain the same Vercel Git
policy because the connected project's root directory is not yet verified.
The documented git.deploymentEnabled=false option disables automatic Git
deployments, including production branch pushes. It does not change GitHub
Actions, branch protection, authentication, migration or release checks.

Before approving a deliberate future Vercel deployment, the project owner
must verify the connected repository, configured root, production branch,
deployment protection and quota, and explicitly authorize the target commit
and environment. Use the supported deliberate deployment path only after
all applicable identity, staging and release requirements are satisfied.
Do not retry rate-limited builds or change required checks to make a PR green.
An existing quota-related status may persist even after the policy is adopted.

This policy does not modify external project settings. Verify its effect in
the actual project after review; older branches that lack the configuration
may still generate automatic attempts. If the connected root is elsewhere,
or project settings override the policy, request owner access and approval
before changing them.

Reference: https://vercel.com/docs/project-configuration/git-configuration

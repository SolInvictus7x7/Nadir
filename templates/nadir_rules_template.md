# Nadir Code Quality Gate

If you have made changes or additions to code, ALWAYS call Nadir MCP tool. If you made changes but didn't touch or generate code, DO NOT call Nadir.

- Pass a brief summary of the task and the code changes you made in the `comments` argument when calling `audit`.
- If Nadir returns `APPROVED`, you may output your final response and end the task.
- If Nadir returns `REJECTED`, fix every issue described in Nadir's feedback and call Nadir again. Do not finish the task until Nadir returns `APPROVED`.
- If Nadir returns an `ERROR` (for example, no active project registered or clean working tree), either resolve the setup issue (such as running `nad listen` in the project directory) or finish by clearly reporting the Nadir error to the user.

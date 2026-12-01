#
# Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#

"""A fake streaming orchestrator, for the tests of the turn that stub the orchestrator."""

from contextlib import asynccontextmanager


def streamed(run_orchestrator):
    """A fake ``orchestrator.stream_orchestrator`` that answers, in one delta, what the fake
    ``run_orchestrator`` returns: every turn but the real-time evaluation one streams."""

    @asynccontextmanager
    async def stream_orchestrator(**kwargs):
        answer = await run_orchestrator(**kwargs)

        class Stream:
            async def deltas(self):
                yield answer[0].message

            async def finalize(self):
                return answer

        yield Stream()

    return stream_orchestrator

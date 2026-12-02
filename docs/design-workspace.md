# Design workspace

Use the selected model as the center of the workspace. A maker can describe a part, inspect the result, ask for a change and slice the selected revision. The approved example was a guide bushing with mounting holes added in the second revision. Its shape, dimensions and messages belong to the example. Production reads these values from the project.

## Layout

On desktop, center the workspace within the window. Put the design name and Prepare slice above the model. Give the model most of the width. Put its dimensions below the drawing and the current task beside it. Keep saved designs, jobs and account controls in the header. Expand history and detailed checks on request.

On phones, stack the preview, measurements and current task in that order. For an empty design, put the description field first. Keep the slice action near the design name. Reserve a separate space for each select arrow. Keep controls accessible by keyboard and touch, with visible focus and no horizontal page scrolling at 320 pixels.

## Workflow

1. Start a design with a blank description. Accept free text and show clarification, progress or errors from the assistant.
2. Show the actual measured model after a successful build. Display its revision, dimensions and available checks. Offer named views for mesh previews. Preserve earlier projects and imported model previews.
3. Use the same assistant panel for revisions. Send the selected revision as the base. Keep the last successful model visible during a build or after failure.
4. Open slice setup for the selected source. Choose a configured profile and submit once. Show job progress, review findings and the available download. Allow a return to design.
5. Preserve role restrictions, saved job access, downloads, reload recovery and existing import support. Opening a different source must invalidate stale results.

## Acceptance

Test the complete description, revision and slice sequence with a desktop browser and a phone viewport. Confirm that the requested revision and profile reach the slicer. Check keyboard access, narrow layouts, failed revisions and switching sources. Inspect the rendered desktop and phone layouts. Distinguish browser fixture results from runs that invoke FreeCAD and OrcaSlicer.

## Execution

Use Jev to assign three independent work areas. One agent owns layout and styling, one owns client state and preview behavior, and one owns browser regression tests. The integration owner reviews the combined changes, runs the tests and records the results on the pull request.

// Register the custom elements through Angular's entry point for both serve and build.
import '../public/microfrontends/context-inspector/index.js';
import '../public/microfrontends/code-editor/index.js';
import '../public/microfrontends/run-metrics/index.js';

import { bootstrapApplication } from '@angular/platform-browser';
import { appConfig } from './app/app.config';
import { AppComponent } from './app/app.component';

bootstrapApplication(AppComponent, appConfig)
  .catch((err) => console.error(err));

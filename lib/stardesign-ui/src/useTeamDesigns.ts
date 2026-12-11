/**
 * The team's designs, for an app's Change dialog: the main design, the STAR
 * set, and asking to edit. Everything `ChangeModal`'s `featured`, `onFeature`
 * and `curated` props need, from the app's design API and one callback that
 * re-fetches the app's own list.
 *
 * pid-designer wires these by hand (it also polls, so an approval made in
 * another tab turns the open diagram editable); EngineDesign, star-openrocket
 * and feed-twin take them from here. The server says which mode it runs
 * (`GET .../featured`): `curated` turns on STAR and requests, and `private`
 * false -- those three -- adds the Everyone tab. A server without the routes
 * answers 404 and everything here stays off.
 */

import { useCallback, useEffect, useState } from 'react';
import type { DesignApi, DocRef, FeaturedState } from './api';

export interface TeamDesigns {
  /** The main design and whether the caller is an admin; null until known,
   *  and against a server with no main design. */
  featured: FeaturedState | null;
  /** Make a design the main one, or (null) unset it. Admins only. */
  onFeature: (ref: DocRef | null, owner: string) => Promise<void>;
  /** `ChangeModal`'s `curated`, or undefined when the server is not curated. */
  curated?: {
    onStar: (ref: DocRef, on: boolean) => Promise<void>;
    onRequest: (ref: DocRef, on: boolean) => Promise<void>;
    onAnswer: (ref: DocRef, email: string, approve: boolean) => Promise<void>;
    everyone: boolean;
  };
}

export function useTeamDesigns<T>(
  api: DesignApi<T>,
  /** Re-fetch the app's design list: starring, approving and choosing main
   *  all change which rows it holds or what they say. */
  relist: () => Promise<unknown> | void,
): TeamDesigns {
  const [featured, setFeatured] = useState<FeaturedState | null>(null);

  const refresh = useCallback(async () => {
    try {
      setFeatured(await api.getFeatured());
    } catch {
      setFeatured(null); // no main design here: nothing to offer
    }
  }, [api]);

  useEffect(() => { void refresh(); }, [refresh]);

  const onFeature = useCallback(async (ref: DocRef | null, owner: string) => {
    if (ref) await api.setFeatured(ref, owner);
    else await api.clearFeatured();
    await relist();
    // Taking main out of STAR, or making a design main, moves both.
    await refresh();
  }, [api, relist, refresh]);

  const curated = featured?.curated
    ? {
        // Absent from an older server, which was private whenever curated.
        everyone: featured.private === false,
        onStar: async (ref: DocRef, on: boolean) => {
          await api.setStar(ref, on);
          await relist();
          await refresh(); // unstarring main also unsets it
        },
        onRequest: async (ref: DocRef, on: boolean) => {
          await api.requestAccess(ref, on);
          await relist();
        },
        onAnswer: async (ref: DocRef, email: string, approve: boolean) => {
          await api.answerAccess(ref, email, approve);
          await relist();
        },
      }
    : undefined;

  return { featured, onFeature, curated };
}

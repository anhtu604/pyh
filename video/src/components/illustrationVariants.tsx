import React, {createContext, useContext} from 'react';
import {Img, staticFile} from 'remotion';
import type {IllustrationVariants} from '../types';

/**
 * 3D.57: sharpened (`.hd.png`) and cut-out (`.cutout.png`) side images of illustrations.
 * The render input only lists side images whose receipts still match the reviewed original,
 * so components swap the file but keep every box, crop and motion exactly as before.
 */
export const IllustrationVariantsContext = createContext<IllustrationVariants>({});

/** Cut-out first (only present for `cutout: true` assets), then sharpened, else the original. */
export const resolveIllustrationPath = (path: string, variants?: IllustrationVariants): string => {
  const variant = variants?.[path];
  return variant?.cutout ?? variant?.hd ?? path;
};

export const useIllustrationPath = (path: string): string =>
  resolveIllustrationPath(path, useContext(IllustrationVariantsContext));

/** Drop-in for `<Img src={staticFile(path)} />` that shows the side image when one is listed. */
export const IllustrationImg: React.FC<Omit<React.ComponentProps<typeof Img>, 'src'> & {path: string}> = ({
  path,
  ...props
}) => <Img {...props} src={staticFile(useIllustrationPath(path))} />;

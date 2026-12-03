using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

public sealed class PrintExportPlan
{
    public int schema_version { get; set; }
    public PrintExportItem[] models { get; set; }
}

public sealed class PrintExportItem
{
    public string id { get; set; }
    public string step { get; set; }
    public string output { get; set; }
    public string step_sha256 { get; set; }
    public double[] nominal_dimensions_mm { get; set; }
    public double? wall_mm { get; set; }
    public double volume_mm3 { get; set; }
    public double[][] reference_samples_mm { get; set; }
}

internal static class ExportParts
{
    private const double DimensionTolerance = 0.002;
    private const double SurfaceTolerance = 0.005;
    private const double RelativeVolumeTolerance = 0.0001;
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = Int32.MaxValue };
    private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false);

    private static void Require(bool condition, string error)
    {
        if (!condition) throw new InvalidOperationException(error);
    }

    private static bool Finite(double value) { return !Double.IsNaN(value) && !Double.IsInfinity(value); }

    private static string Sha(string path)
    {
        using (var file = File.OpenRead(path))
        using (var sha256 = SHA256.Create())
            return BitConverter.ToString(sha256.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
    }

    private static string WorkspacePath(string root, string path)
    {
        Require(!String.IsNullOrWhiteSpace(path) && Path.IsPathRooted(path), "Expected an absolute input or output path.");
        string full = Path.GetFullPath(path);
        Require(full.StartsWith(root, StringComparison.OrdinalIgnoreCase), "Path is outside the project: " + full);
        return full;
    }

    private static void ReplaceFile(string source, string target)
    {
        if (File.Exists(target)) File.Replace(source, target, null);
        else File.Move(source, target);
    }

    private static void WriteReport(string path, object result)
    {
        string staging = path + ".pending";
        File.WriteAllText(staging, Json.Serialize(result) + System.Environment.NewLine, Utf8);
        ReplaceFile(staging, path);
    }

    private static PrintExportPlan LoadPlan(string path, string root)
    {
        var plan = Json.Deserialize<PrintExportPlan>(File.ReadAllText(path, Utf8));
        Require(plan != null && plan.schema_version == 1 && plan.models != null && plan.models.Length > 0,
            "Expected schema_version 1 and a nonempty models list.");
        var ids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var outputs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var item in plan.models)
        {
            Require(item != null && item.id != null && Regex.IsMatch(item.id, "^[A-Za-z0-9][A-Za-z0-9_-]*$") && ids.Add(item.id),
                "Missing, invalid or repeated model id.");
            item.step = WorkspacePath(root, item.step);
            item.output = WorkspacePath(root, item.output);
            Require(File.Exists(item.step) && new[] { ".step", ".stp" }.Contains(Path.GetExtension(item.step).ToLowerInvariant()),
                "STEP file missing: " + item.step);
            Require(Path.GetExtension(item.output).Equals(".sldprt", StringComparison.OrdinalIgnoreCase) && outputs.Add(item.output),
                "Expected unique SolidWorks part target: " + item.output);
            Require(item.step_sha256 != null && Regex.IsMatch(item.step_sha256, "^[a-fA-F0-9]{64}$"), "Invalid STEP hash: " + item.id);
            Require(Sha(item.step).Equals(item.step_sha256, StringComparison.OrdinalIgnoreCase), "STEP SHA256 changed: " + item.id);
            Require(item.nominal_dimensions_mm != null && item.nominal_dimensions_mm.Length == 3 &&
                    item.nominal_dimensions_mm.All(x => Finite(x) && x > 0) && Finite(item.volume_mm3) && item.volume_mm3 > 0,
                "Invalid model dimensions or volume: " + item.id);
            Require(!item.wall_mm.HasValue || (Finite(item.wall_mm.Value) && item.wall_mm.Value > 0 &&
                    item.wall_mm.Value < item.nominal_dimensions_mm[2]), "Invalid wall thickness: " + item.id);
            Require(item.reference_samples_mm != null && item.reference_samples_mm.Length >= 8 &&
                    item.reference_samples_mm.All(x => x != null && x.Length == 3 && x.All(Finite)),
                "Expected at least eight valid boundary samples in mm: " + item.id);
        }
        return plan;
    }

    private static double[] Bounds(Body2 solid)
    {
        var result = new double[6];
        for (int axis = 0; axis < 3; ++axis)
            for (int sign = -1; sign <= 1; sign += 2)
            {
                var direction = new double[3];
                direction[axis] = sign;
                double x, y, z;
                Require(solid.GetExtremePoint(direction[0], direction[1], direction[2], out x, out y, out z),
                    "Native extreme-point query failed.");
                result[axis + (sign > 0 ? 3 : 0)] = new[] { x, y, z }[axis] * 1000;
            }
        return result;
    }

    private static double Volume(ModelDoc2 doc)
    {
        var extension = doc.Extension;
        MassProperty2 properties = null;
        try
        {
            properties = (MassProperty2)extension.CreateMassProperty2();
            Require(properties != null, "Native mass properties unavailable.");
            properties.AccuracyLevel = (int)swMassPropertyAccuracyLevel_e.swMassPropertyAccuracyLevel_Higher;
            properties.UseSystemUnits = true;
            Require(properties.Recalculate(), "Native mass properties did not recalculate.");
            return properties.Volume * 1e9;
        }
        finally { SwSession.Release(properties); SwSession.Release(extension); }
    }

    private static double SampleDistance(object[] faces, double[][] reference)
    {
        double maxDistance = 0;
        foreach (var point in reference)
        {
            var p = point.Select(x => x * 0.001).ToArray();
            double closest = Double.PositiveInfinity;
            foreach (Face2 face in faces)
            {
                var candidate = face.GetClosestPointOn(p[0], p[1], p[2]) as double[];
                if (candidate == null || candidate.Length < 3) continue;
                double square = 0;
                for (int i = 0; i < 3; ++i)
                {
                    double error = candidate[i] - p[i];
                    square += error * error;
                }
                closest = Math.Min(closest, Math.Sqrt(square) * 1000);
                if (closest < 1e-7) break;
            }
            maxDistance = Math.Max(maxDistance, closest);
        }
        return maxDistance;
    }

    private static object Verify(ModelDoc2 doc, PrintExportItem model, out bool volumeAccepted)
    {
        Require(doc.GetType() == (int)swDocumentTypes_e.swDocPART, "Expected a native part.");
        var part = (PartDoc)doc;
        var bodies = (object[])part.GetBodies2((int)swBodyType_e.swSolidBody, false);
        var sheets = (object[])part.GetBodies2((int)swBodyType_e.swSheetBody, false);
        object[] faces = null;
        try
        {
            Require(bodies != null && bodies.Length == 1 && (sheets == null || sheets.Length == 0),
                "The part must contain exactly one solid and no sheet bodies.");
            var solid = (Body2)bodies[0];
            var faults = solid.Check3;
            try { Require(faults == null || faults.Count == 0, "SolidWorks Check3 reported BREP faults."); }
            finally { SwSession.Release(faults); }

            double[] dims = model.nominal_dimensions_mm;
            double[] bounds = Bounds(solid);
            double[] target = { -dims[0]/2, -dims[1]/2, 0.0, dims[0]/2, dims[1]/2, dims[2] };
            double boundError = bounds.Zip(target, (a, b) => Math.Abs(a - b)).Max();
            Require(Finite(boundError) && boundError <= DimensionTolerance,
                "Native part does not match size or datum: bounds error " + boundError.ToString("G8", CultureInfo.InvariantCulture) + " mm.");

            faces = (object[])solid.GetFaces();
            Require(faces != null && faces.Length != 0, "Native part has no faces.");
            int top = 0, floor = 0, ceiling = 0, sidePlanes = 0;
            Face2 topFace = null, cavityCeiling = null;
            double topZ = 0, floorZ = 0, ceilingZ = 0;
            var innerPlanes = new HashSet<string>();
            foreach (Face2 face in faces)
            {
                var surface = (Surface)face.GetSurface();
                try
                {
                    if (!surface.IsPlane()) continue;
                    var plane = (double[])surface.PlaneParams;
                    if (Math.Abs(plane[2]) > 1 - 1e-8)
                    {
                        double z = plane[5] * 1000;
                        int loops = face.GetLoopCount();
                        if (Math.Abs(z-dims[2]) <= DimensionTolerance && loops == 1) { ++top; topFace = face; topZ = z; }
                        else if (Math.Abs(z) <= DimensionTolerance && loops == (model.wall_mm.HasValue ? 2 : 1)) { ++floor; floorZ = z; }
                        else if (model.wall_mm.HasValue && Math.Abs(z-dims[2]+model.wall_mm.Value) <= DimensionTolerance && loops == 1)
                        { ++ceiling; cavityCeiling = face; ceilingZ = z; }
                        else throw new InvalidOperationException("Unexpected horizontal face or loop topology at Z=" + z);
                    }
                    else for (int axis = 0; axis < 2; ++axis)
                        if (Math.Abs(plane[axis]) > 1 - 1e-8)
                        {
                            double coordinate = plane[axis+3] * 1000;
                            if (Math.Abs(Math.Abs(coordinate) - dims[axis]/2) <= DimensionTolerance) ++sidePlanes;
                            else if (model.wall_mm.HasValue && Math.Abs(Math.Abs(coordinate) - dims[axis]/2 + model.wall_mm.Value) <= DimensionTolerance)
                                innerPlanes.Add(axis + ":" + Math.Sign(coordinate));
                        }
                }
                finally { SwSession.Release(surface); }
            }
            Require(top == 1 && floor == 1 && ceiling == (model.wall_mm.HasValue ? 1 : 0) && sidePlanes == 4
                    && innerPlanes.Count == (model.wall_mm.HasValue ? 4 : 0),
                "Native solid cap, bottom opening or straight-wall thickness differs.");

            double nativeEstimate = Volume(doc);
            double outerArea, innerArea;
            string method, edgeIntegrationError = null;
            try
            {
                outerArea = NativeSectionArea.Measure(topFace);
                innerArea = cavityCeiling == null ? 0 : NativeSectionArea.Measure(cavityCeiling);
                method = "Green integral of native horizontal edges and measured prismatic heights";
            }
            catch (Exception error)
            {
                edgeIntegrationError = error.Message;
                outerArea = topFace.GetArea() * 1e6;
                innerArea = cavityCeiling == null ? 0 : cavityCeiling.GetArea() * 1e6;
                method = "SolidWorks native trimmed planar face areas and measured prismatic heights";
            }
            double volume = outerArea * (topZ-floorZ) - innerArea * (ceilingZ-floorZ);
            double relative = Math.Abs(volume - model.volume_mm3) / model.volume_mm3;
            Require(Finite(relative) && volume > 0, "Invalid volume for the native prismatic solid.");
            volumeAccepted = relative <= RelativeVolumeTolerance;
            double distance = SampleDistance(faces, model.reference_samples_mm);
            Require(Finite(distance) && distance <= SurfaceTolerance,
                "Native part boundary differs: maximum sample distance = " + distance.ToString("G8", CultureInfo.InvariantCulture) + " mm.");

            return new {
                solid_count = 1, sheet_body_count = 0, check3_faults = 0, face_count = faces.Length,
                bounds_mm = bounds, max_bound_error_mm = boundError, volume_mm3 = volume,
                volume_method = method, volume_check_passed = volumeAccepted,
                edge_integral_diagnostic = edgeIntegrationError,
                native_mass_property_volume_estimate_mm3 = nativeEstimate,
                native_mass_property_relative_error = Math.Abs(nativeEstimate-model.volume_mm3)/model.volume_mm3,
                outer_section_area_mm2 = outerArea, inner_section_area_mm2 = innerArea,
                relative_volume_error = relative, top_plane_count = top, bottom_plane_count = floor,
                bottom_loop_count = model.wall_mm.HasValue ? 2 : 1, ceiling_plane_count = ceiling,
                outer_straight_plane_count = sidePlanes, inner_straight_plane_count = innerPlanes.Count,
                cavity_open_at_z_zero = model.wall_mm.HasValue, boundary_sample_count = model.reference_samples_mm.Length,
                max_reference_sample_distance_mm = distance
            };
        }
        finally { SwSession.ReleaseAll(faces); SwSession.ReleaseAll(sheets); SwSession.ReleaseAll(bodies); }
    }

    private static void ClosePart(SldWorks app, ref ModelDoc2 doc)
    {
        if (doc == null) return;
        try { app.CloseDoc(doc.GetTitle()); }
        finally { SwSession.Release(doc); doc = null; }
    }

    private static Dictionary<string, object> Convert(SldWorks app, PrintExportItem model, string working)
    {
        SwSession.RequireHeadroom();
        string stage = Path.Combine(working, model.id);
        Directory.CreateDirectory(stage);
        string source = Path.Combine(stage, model.id + "-source.stp");
        string candidate = Path.Combine(stage, Path.GetFileName(model.output));
        string verificationStep = Path.Combine(stage, model.id + "-native-check.stp");
        File.Copy(model.step, source, false);
        Require(Sha(source).Equals(model.step_sha256, StringComparison.OrdinalIgnoreCase), "Source copy hash mismatch.");

        ModelDoc2 doc = null;
        int importErrors = 0, saveErrors = 0, saveWarnings = 0, reopenErrors = 0, reopenWarnings = 0;
        object importGeometry;
        bool importVolumeOk;
        try
        {
            Console.WriteLine(model.id + ": STEP import and geometry check");
            doc = (ModelDoc2)app.LoadFile4(source, "r", null, ref importErrors);
            Require(doc != null && importErrors == 0, "STEP import failed: " + importErrors);
            importGeometry = Verify(doc, model, out importVolumeOk);
            doc.ClearSelection2(true);
            var extension = doc.Extension;
            try
            {
                Require(extension.SaveAs(candidate, (int)swSaveAsVersion_e.swSaveAsCurrentVersion,
                    (int)swSaveAsOptions_e.swSaveAsOptions_Silent, null, ref saveErrors, ref saveWarnings)
                    && saveErrors == 0 && File.Exists(candidate), "Saving native part failed: " + saveErrors);
            }
            finally { SwSession.Release(extension); }
            Require((saveWarnings & (int)swFileSaveWarning_e.swFileSaveWarning_RebuildError) == 0,
                "Native part had an error on save.");
        }
        finally { ClosePart(app, ref doc); }

        Require(app.GetDocumentCount() == 0, "Original import document is still loaded.");
        File.Delete(source); // This path is a working copy made inside the dedicated staging folder.
        Require(!File.Exists(source), "The source copy must be absent for native reopening.");
        SwSession.RequireHeadroom();
        object nativeGeometry;
        bool nativeVolumeOk;
        string candidateHash = Sha(candidate);
        try
        {
            Console.WriteLine(model.id + ": native read-only reopen and geometry check");
            doc = (ModelDoc2)app.OpenDoc6(candidate, (int)swDocumentTypes_e.swDocPART,
                (int)(swOpenDocOptions_e.swOpenDocOptions_Silent | swOpenDocOptions_e.swOpenDocOptions_ReadOnly),
                "", ref reopenErrors, ref reopenWarnings);
            Require(doc != null && reopenErrors == 0 && String.Equals(Path.GetFullPath(doc.GetPathName()), candidate,
                StringComparison.OrdinalIgnoreCase), "Native file could not be reopened: " + reopenErrors);
            var dependencies = doc.GetDependencies2(false, false, false) as object[];
            Require(dependencies == null || dependencies.Length == 0,
                "Reopened SolidWorks part has external file dependencies.");
            nativeGeometry = Verify(doc, model, out nativeVolumeOk);
            if (!importVolumeOk || !nativeVolumeOk)
            {
                Console.WriteLine(model.id + ": native model passed shape checks; exporting supplementary STEP for independent volume verification");
                doc.ClearSelection2(true);
                var extension = doc.Extension;
                try
                {
                    int errors = 0, warnings = 0;
                    Require(extension.SaveAs(verificationStep, (int)swSaveAsVersion_e.swSaveAsCurrentVersion,
                        (int)(swSaveAsOptions_e.swSaveAsOptions_Silent | swSaveAsOptions_e.swSaveAsOptions_Copy),
                        null, ref errors, ref warnings) && errors == 0 && File.Exists(verificationStep),
                        "Supplementary STEP export from native model failed: " + errors);
                }
                finally { SwSession.Release(extension); }
            }
        }
        finally { ClosePart(app, ref doc); }

        Require(app.GetDocumentCount() == 0 && Sha(candidate) == candidateHash,
            "Native document did not close or changed on read-only reopen.");
        bool accepted = importVolumeOk && nativeVolumeOk;
        var result = new Dictionary<string, object> {
            {"id", model.id}, {"passed", accepted}, {"step_sha256", model.step_sha256}, {"output_sha256", candidateHash},
            {"representation", "native SolidWorks part with imported solid geometry"}, {"editable_feature_tree", false},
            {"import_errors", importErrors}, {"save_errors", saveErrors}, {"save_warnings", saveWarnings},
            {"open_errors", reopenErrors}, {"open_warnings", reopenWarnings}, {"reopened_without_source_copy", true},
            {"external_file_dependencies", new string[0]},
            {"imported_geometry", importGeometry}, {"reopened_geometry", nativeGeometry}
        };
        if (accepted)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(model.output));
            ReplaceFile(candidate, model.output);
            Require(Sha(model.output) == candidateHash, "Published native file changed.");
            Console.WriteLine(model.id + ": verified SLDPRT published");
        }
        else
        {
            result["pending_occt_check"] = true;
            result["candidate_path"] = candidate;
            result["verification_step_path"] = verificationStep;
            result["verification_step_sha256"] = Sha(verificationStep);
            Console.WriteLine(model.id + ": native reread verified; supplementary volume check pending");
        }
        return result;
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length != 4)
        {
            Console.Error.WriteLine("Usage: ExportParts plan.json report.json workspace SolidWorks.exe");
            return 2;
        }

        Console.OutputEncoding = Utf8;
        try
        {
            string root = Path.GetFullPath(args[2]).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            string manifest = WorkspacePath(root, args[0]);
            string report = WorkspacePath(root, args[1]);
            var plan = LoadPlan(manifest, root);
            string working = Path.Combine(root, ".tmp", "printing-build", "solidworks-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(working);
            Directory.CreateDirectory(Path.GetDirectoryName(report));
            var results = new List<object>();
            int failures = 0, pending = 0;
            using (var session = new SwSession())
            {
                session.Open(args[3]);
                string revision = session.App.RevisionNumber();
                foreach (var model in plan.models)
                {
                    try
                    {
                        var result = Convert(session.App, model, working);
                        if (result.ContainsKey("pending_occt_check")) ++pending;
                        results.Add(result);
                    }
                    catch (Exception error)
                    {
                        ++failures;
                        Console.Error.WriteLine(model.id + ": " + error.Message);
                        results.Add(new { id = model.id, passed = false, error = error.Message });
                        // The session is dedicated and began with no documents of the user's.
                        if (session.App.GetDocumentCount() > 0) session.App.CloseAllDocuments(true);
                    }
                    WriteReport(report, new {
                        schema_version = 1, passed = failures == 0 && pending == 0 && results.Count == plan.models.Length,
                        incomplete = results.Count != plan.models.Length, solidworks_revision = revision,
                        pending_occt_checks = pending,
                        dimension_tolerance_mm = DimensionTolerance, surface_sample_tolerance_mm = SurfaceTolerance,
                        relative_volume_tolerance = RelativeVolumeTolerance, models = results
                    });
                }
            }
            return failures != 0 ? 1 : (pending != 0 ? 3 : 0);
        }
        catch (Exception error) { Console.Error.WriteLine(error); return 2; }
    }
}

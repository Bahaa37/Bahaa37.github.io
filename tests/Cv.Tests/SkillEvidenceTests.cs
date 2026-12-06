using Cv.Application;
using Cv.Domain;

namespace Cv.Tests;

public class SkillEvidenceTests
{
    private static ExperienceEntry Role(string company, params Highlight[] highlights) => new()
    {
        Company = company,
        Role = "Engineer",
        Period = new DateRange(YearMonth.Parse("2023-01"), null),
        Highlights = highlights,
    };

    [Fact]
    public void FindsAnEmployerFromHighlightText()
    {
        ExperienceEntry[] experience =
        [
            Role("PS Digital", new Highlight { Text = "Replaced Entity Framework with Dapper." }),
        ];

        var evidence = SkillEvidence.For(new SkillGroup { Category = "Data", Skills = ["Dapper"] }, experience);

        Assert.Equal(["PS Digital"], evidence[0].UsedAt);
    }

    [Fact]
    public void FindsAnEmployerFromATag()
    {
        ExperienceEntry[] experience =
        [
            Role("Andalusia", new Highlight { Text = "Built an agent.", Tags = ["Copilot Studio"] }),
        ];

        var evidence = SkillEvidence.For(
            new SkillGroup { Category = "AI", Skills = ["Microsoft Copilot Studio"] },
            experience);

        Assert.Equal(["Andalusia"], evidence[0].UsedAt);
    }

    [Fact]
    public void DoesNotMatchASkillNameInsideALongerWord()
    {
        // "Git" must not match "digital", and "React" must not match "reactive".
        ExperienceEntry[] experience =
        [
            Role("PS Digital", new Highlight { Text = "Worked on a digital reactive platform." }),
        ];

        var evidence = SkillEvidence.For(
            new SkillGroup { Category = "Tools", Skills = ["Git", "React"] },
            experience);

        Assert.All(evidence, e => Assert.Empty(e.UsedAt));
    }

    [Fact]
    public void ListsEachEmployerOnlyOnceEvenWithSeveralMatchingHighlights()
    {
        ExperienceEntry[] experience =
        [
            Role("Andalusia",
                new Highlight { Text = "Used Dapper here." },
                new Highlight { Text = "Also used Dapper there." }),
        ];

        var evidence = SkillEvidence.For(new SkillGroup { Category = "Data", Skills = ["Dapper"] }, experience);

        Assert.Equal(["Andalusia"], evidence[0].UsedAt);
    }

    [Fact]
    public void ReportsNoEvidenceRatherThanGuessing()
    {
        ExperienceEntry[] experience = [Role("PS Digital", new Highlight { Text = "Did unrelated work." })];

        var evidence = SkillEvidence.For(new SkillGroup { Category = "Data", Skills = ["Redis"] }, experience);

        Assert.False(evidence[0].HasEvidence);
    }

    // The same walk up to the repository's cv.json that RealCvDocumentTests makes: the
    // tests run against the real file, and the output folder moves with --artifacts-path.
    private static CvDocument LoadRealDocument()
    {
        DirectoryInfo? directory = new DirectoryInfo(AppContext.BaseDirectory);

        while (directory is not null)
        {
            var candidate = Path.Combine(directory.FullName, "src", "Cv.Web", "wwwroot", "data", "cv.json");
            if (File.Exists(candidate))
            {
                return CvJson.Deserialize(File.ReadAllText(candidate));
            }

            directory = directory.Parent;
        }

        throw new FileNotFoundException(
            "Could not locate src/Cv.Web/wwwroot/data/cv.json by walking up from the test output directory.");
    }

    [Theory]
    [InlineData("Helped choose a modular monolith over microservices.", false)]
    [InlineData("Argued for a modular monolith over a microservices design.", false)]
    [InlineData("Ran the platform for over three years on microservices.", true)]
    public void ASkillNamedAsTheRejectedAlternativeIsNotAUse(string text, bool cited)
    {
        // "over", "instead of" or "rather than" right before the match names it as the
        // thing that was turned down, so citing it claims a use the record does not
        // support. A number or a preposition in between ("three years on") makes the
        // marker about something else, and the match stays a use.
        ExperienceEntry[] experience = [Role("MEEM Development", new Highlight { Text = text })];

        var evidence = SkillEvidence.For(
            new SkillGroup { Category = "Architecture", Skills = ["Microservices"] },
            experience);

        Assert.Equal(cited, evidence[0].HasEvidence);
    }

    [Fact]
    public void ATagStillCountsWhereTheTextRejectsTheSkill()
    {
        // A tag is an explicit claim, not prose: the rejected-alternative rule reads text only.
        ExperienceEntry[] experience =
        [
            Role("MEEM Development", new Highlight
            {
                Text = "Helped choose a modular monolith over microservices.",
                Tags = ["Microservices"],
            }),
        ];

        var evidence = SkillEvidence.For(
            new SkillGroup { Category = "Architecture", Skills = ["Microservices"] },
            experience);

        Assert.Equal(["MEEM Development"], evidence[0].UsedAt);
    }

    [Theory]
    [InlineData("Migrated the data access to EF Core.", "Entity Framework Core")]
    [InlineData("Tuned the slow queries on SQL Server.", "Microsoft SQL Server")]
    [InlineData("Upgraded the services to .NET 10.", ".NET 9 / .NET 10")]
    [InlineData("Shipped the middleware on .NET 9.", ".NET 9 / .NET 10")]
    public void AnExactSynonymCitesTheSkillItNames(string text, string skill)
    {
        // The record's own wording ("EF Core", "SQL Server", ".NET 10") names the skill
        // as truly as the vocabulary's spelling does.
        ExperienceEntry[] experience = [Role("Andalusia", new Highlight { Text = text })];

        var evidence = SkillEvidence.For(new SkillGroup { Category = "Data", Skills = [skill] }, experience);

        Assert.Equal(["Andalusia"], evidence[0].UsedAt);
    }

    [Fact]
    public void EntityFrameworkInTheRecordDoesNotCiteEntityFrameworkCore()
    {
        // "Entity Framework" was an alias of "Entity Framework Core" and is not one: this
        // sentence is about the role where Dapper replaced Entity Framework.
        ExperienceEntry[] experience =
        [
            Role("PS Digital", new Highlight { Text = "Replaced Entity Framework with Dapper on the hot paths." }),
        ];

        var evidence = SkillEvidence.For(
            new SkillGroup { Category = "Data", Skills = ["Entity Framework Core", "Dapper"] },
            experience);

        Assert.Empty(evidence[0].UsedAt);
        Assert.Equal(["PS Digital"], evidence[1].UsedAt);
    }

    [Fact]
    public void TheRealMeemRoleHasAStackLineWithoutMicroservices()
    {
        // The real MEEM bullet says he "helped choose a modular monolith over
        // microservices". A stack line naming Microservices there stated the opposite of
        // the decision the record holds.
        var document = LoadRealDocument();
        var meem = document.Experience.Single(entry => entry.Company == "MEEM Development");

        var line = SkillEvidence.ForRole(meem, document.SkillGroups);

        Assert.NotEmpty(line);
        Assert.DoesNotContain("Microservices", line);
    }
}
